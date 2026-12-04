"""Tests for the Weixin (iLink personal WeChat) channel.

Offline only: no network. The iLink HTTP surface is exercised through a fake
client so the transport's poll/authorize/normalize/send logic is covered
without touching ilinkai.weixin.qq.com.
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest

from kiro_crew.messaging.transport import InboundMessage
from kiro_crew.testing.wait import await_until
from kiro_crew.weixin.client import (
    EP_SEND_MESSAGE,
    ILINK_APP_ID,
    ITEM_TEXT,
    MSG_STATE_FINISH,
    MSG_TYPE_BOT,
    ContextTokenStore,
    TypingTicketCache,
    WeixinClient,
    WeixinSendError,
    _base_info,
    _headers,
    protocol_error_code,
)
from kiro_crew.weixin.renderer import (
    WEIXIN_CHUNK_LIMIT,
    normalize_markdown,
    render_chunks,
    split_markdown_blocks,
)
from kiro_crew.weixin.transport import WeixinTransport


# ── protocol headers ──────────────────────────────────────────────────────────
def test_declared_capabilities_match_the_directions_actually_implemented():
    """Each ``files`` flag must track a real code path, per direction.

    The flag is a contract read by capability-aware callers (and, per the
    channel-plugin RFC, eventually by the agent's own tool surface), so it is
    wrong in BOTH directions: claiming a capability the transport lacks, and
    denying one it has. Inbound landed (``weixin/media.py`` CDN download +
    AES-128-ECB decrypt, fed through ``weixin/attachments.py``); outbound, the
    renderer uploads an inline image reference as a picture
    (``weixin/media_upload.py``).
    """
    from kiro_crew.weixin.transport import WEIXIN_CAPABILITIES

    assert WEIXIN_CAPABILITIES.files_inbound is True
    assert WEIXIN_CAPABILITIES.files_outbound is True


def test_headers_carry_required_ilink_fields():
    h = _headers("abc123", '{"k":1}')
    assert h["AuthorizationType"] == "ilink_bot_token"
    assert h["Authorization"] == "Bearer abc123"
    assert h["Content-Type"] == "application/json"
    assert h["iLink-App-Id"] == ILINK_APP_ID
    assert int(h["iLink-App-ClientVersion"]) > 0
    # Content-Length must be the UTF-8 byte length, not the char count.
    assert h["Content-Length"] == "7"
    assert h["X-WECHAT-UIN"]


def test_headers_reuse_one_uin_across_requests():
    """iLink binds the bot session to the UIN seen at authorization.

    Re-rolling ``X-WECHAT-UIN`` per request made the first ``getupdates``
    long-poll after a QR login come back ``-14`` (session expired), so every
    request in a process must present the same UIN.
    """
    first = _headers("abc123", "{}")["X-WECHAT-UIN"]
    assert all(_headers("abc123", "{}")["X-WECHAT-UIN"] == first for _ in range(5))
    # Independent of token/body, since it identifies the client, not the call.
    assert _headers(None, '{"k":1}')["X-WECHAT-UIN"] == first


def test_headers_omit_authorization_without_credential():
    assert "Authorization" not in _headers(None, "{}")


def test_content_length_counts_utf8_bytes():
    body = '{"t":"你好"}'
    assert _headers(None, body)["Content-Length"] == str(len(body.encode("utf-8")))


def test_base_info_pins_channel_version():
    assert "channel_version" in _base_info()


# ── state stores ──────────────────────────────────────────────────────────────
def test_context_store_round_trips_through_disk(tmp_path):
    store = ContextTokenStore(str(tmp_path))
    store.set("acct1", "userA", "ctx-A")
    store.set("acct1", "userB", "ctx-B")
    assert store.get("acct1", "userA") == "ctx-A"

    # A fresh store restores what the previous one persisted (reply continuity
    # across gateway restarts).
    revived = ContextTokenStore(str(tmp_path))
    assert revived.get("acct1", "userA") is None  # not restored yet
    revived.restore("acct1")
    assert revived.get("acct1", "userA") == "ctx-A"
    assert revived.get("acct1", "userB") == "ctx-B"


def test_a_fresh_token_set_during_a_slow_discard_write_reaches_disk(tmp_path, monkeypatch):
    """``discard`` and ``set`` both rewrite the account's file from the cache on
    worker threads. The discard's write is held open here; a fresh token the
    peer stores meanwhile must still be what the file ends up holding, which it
    is only when the second writer waits for the first one's write to land."""
    import kiro_crew.weixin.client as mod

    store = ContextTokenStore(str(tmp_path))
    store.set("acct", "peer", "old")
    discard_writing = threading.Event()
    release_discard = threading.Event()
    real_write = mod._atomic_json_write

    def slow_write(path, payload):
        if payload == {}:
            discard_writing.set()
            assert release_discard.wait(timeout=10)
        real_write(path, payload)

    monkeypatch.setattr(mod, "_atomic_json_write", slow_write)
    discard = threading.Thread(target=store.discard, args=("acct", "peer", "old"))
    discard.start()
    assert discard_writing.wait(timeout=10)

    class _ObservedLock:
        """The store's lock, reporting when the second writer reaches it."""

        def __init__(self, inner):
            self._inner = inner
            self.reached = threading.Event()

        def __enter__(self):
            self.reached.set()
            return self._inner.__enter__()

        def __exit__(self, *exc):
            return self._inner.__exit__(*exc)

    observed = _ObservedLock(store._lock)
    store._lock = observed  # type: ignore[assignment]
    refresh = threading.Thread(target=store.set, args=("acct", "peer", "fresh"))
    refresh.start()
    assert observed.reached.wait(timeout=10), "the second writer never reached the lock"
    release_discard.set()
    discard.join(timeout=10)
    refresh.join(timeout=10)
    assert not discard.is_alive() and not refresh.is_alive()

    assert store.get("acct", "peer") == "fresh"
    reloaded = ContextTokenStore(str(tmp_path))
    reloaded.restore("acct")
    assert reloaded.get("acct", "peer") == "fresh"


def test_context_store_is_scoped_per_account(tmp_path):
    store = ContextTokenStore(str(tmp_path))
    store.set("acct1", "sameuser", "one")
    store.set("acct2", "sameuser", "two")
    assert store.get("acct1", "sameuser") == "one"
    assert store.get("acct2", "sameuser") == "two"


@pytest.mark.parametrize("payload", ["[]", '["userA", "ctx-A"]', '"ctx-A"', "7", "null"])
def test_context_store_ignores_a_reply_context_file_that_is_not_an_object(
    tmp_path, caplog, payload
):
    # restore() runs in connect(); a well-formed but non-object file must take
    # the same "warn and continue" path as an undecodable one, not raise out
    # of connect and keep the channel from starting.
    store = ContextTokenStore(str(tmp_path))
    store.set("acct1", "userA", "ctx-A")
    (path,) = tmp_path.rglob("acct1.context-tokens.json")
    path.write_text(payload, encoding="utf-8")

    revived = ContextTokenStore(str(tmp_path))
    with caplog.at_level("WARNING", logger="kiro_crew.weixin.client"):
        try:
            revived.restore("acct1")
        except Exception as exc:  # noqa: BLE001 - any escape stops the channel
            pytest.fail(f"restore() raised out of connect on a {payload} file: {exc!r}")

    assert revived.get("acct1", "userA") is None
    assert "failed to restore reply context" in caplog.text
    # The next inbound message still persists a fresh, restorable object.
    revived.set("acct1", "userB", "ctx-B")
    again = ContextTokenStore(str(tmp_path))
    again.restore("acct1")
    assert again.get("acct1", "userB") == "ctx-B"


def test_typing_ticket_cache_expires_entries():
    cache = TypingTicketCache(ttl_seconds=0.0)
    cache.set("u1", "ticket")
    assert cache.get("u1") is None  # already stale


def test_typing_ticket_cache_returns_fresh_entries():
    cache = TypingTicketCache(ttl_seconds=600.0)
    cache.set("u1", "ticket")
    assert cache.get("u1") == "ticket"
    assert cache.get("absent") is None


# ── renderer ──────────────────────────────────────────────────────────────────
def test_normalize_markdown_collapses_blank_runs_outside_fences():
    assert normalize_markdown("a\n\n\n\nb") == "a\n\nb"


def test_normalize_markdown_preserves_blank_lines_inside_fences():
    src = "```\nx\n\n\n\ny\n```"
    assert normalize_markdown(src).count("\n\n\n") == 1


_BLANKS_IN_FENCE = {
    "tilde": "~~~py\ndef a():\n    pass\n\n\ndef b():\n    pass\n~~~",
    "four-backtick": "````md\n```py\nx = 1\n```\n\n\nafter the inner fence\n````",
    "four-backtick-plain": "````\nline one\n\n\n\nline two\n````",
}


@pytest.mark.parametrize("text", _BLANKS_IN_FENCE.values(), ids=list(_BLANKS_IN_FENCE))
def test_a_tilde_or_longer_fence_keeps_its_blank_lines(text):
    assert normalize_markdown(text) == text
    assert render_chunks(text) == [text]


def test_a_fence_indented_under_a_list_item_still_keeps_its_blank_lines():
    text = "1. Run it:\n\n    ```py\n    a = 1\n\n\n    b = 2\n    ```"
    assert normalize_markdown(text) == text
    assert render_chunks(text) == [text]


def test_a_shorter_or_other_run_does_not_close_a_fence():
    text = "~~~\n```\n\n\n~~\nx\n~~~\n\n\n\nafter"
    assert normalize_markdown(text) == "~~~\n```\n\n\n~~\nx\n~~~\n\nafter"


def test_split_markdown_blocks_keeps_a_tilde_fence_as_one_block():
    blocks = split_markdown_blocks("intro\n\n~~~\na=1\n\n\nb=2\n~~~\n\nouttro")
    assert blocks == ["intro", "~~~\na=1\n\n\nb=2\n~~~", "outtro"]


def test_split_markdown_blocks_keeps_a_fence_as_one_block():
    blocks = split_markdown_blocks("intro\n\n```py\na=1\n\nb=2\n```\n\nouttro")
    assert blocks[0] == "intro"
    assert blocks[1].startswith("```py") and blocks[1].endswith("```")
    assert "a=1" in blocks[1] and "b=2" in blocks[1]
    assert blocks[2] == "outtro"


def test_render_chunks_keeps_short_multiline_replies_as_one_message():
    # Multi-paragraph replies must NOT fan out into many bubbles.
    out = render_chunks("line one\n\nline two\n\nline three")
    assert len(out) == 1


def test_render_chunks_returns_empty_for_blank_content():
    assert render_chunks("") == []
    assert render_chunks("   \n\n ") == []


def test_render_chunks_splits_oversized_content_within_the_limit():
    body = "\n\n".join(["x" * 500] * 20)  # ~10k chars
    out = render_chunks(body)
    assert len(out) > 1
    assert all(len(c) <= WEIXIN_CHUNK_LIMIT for c in out)


def _fence_lines(chunk: str) -> int:
    return sum(line.startswith("```") for line in chunk.split("\n"))


def test_render_chunks_reopens_a_code_block_cut_across_chunks():
    # Each chunk is its own bubble: one that opens a fence must close it, and the
    # next must reopen it with the same info string, or its code renders as prose.
    code = "\n".join(f"value_{i} = compute({i})  # step {i}" for i in range(300))
    text = f"intro\n\n```python\n{code}\n```\n\nouttro"
    out = render_chunks(text)
    assert len(out) > 1
    assert all(_fence_lines(c) % 2 == 0 for c in out)
    assert all(len(c) <= WEIXIN_CHUNK_LIMIT for c in out)
    assert out[1].startswith("```python\n")


def test_render_chunks_never_cuts_a_line_mid_way():
    code = "\n".join(f"value_{i} = compute({i})  # step {i}" for i in range(300))
    text = f"```python\n{code}\n```"
    source_lines = set(text.split("\n"))
    for chunk in render_chunks(text):
        assert all(line in source_lines for line in chunk.split("\n"))


def test_render_chunks_holds_the_limit_when_a_fence_line_admits_no_clean_cut():
    # A line no cut can split cleanly is placed whole with its fence scaffolding
    # on top; iLink's limit is the channel's own, so it still binds every chunk.
    limit = 200
    text = "```" + "a" * 40 + "\n" + "\n".join(["`" * (limit - 5)] * 3) + "\n```"
    out = render_chunks(text, limit)
    assert all(len(c) <= limit for c in out)
    # Nothing is dropped to meet the limit: every source backtick still arrives.
    assert "".join(out).count("`") >= text.count("`")


def test_render_chunks_hard_splits_a_single_oversized_block():
    out = render_chunks("y" * (WEIXIN_CHUNK_LIMIT * 2 + 10))
    assert len(out) == 3
    assert all(len(c) <= WEIXIN_CHUNK_LIMIT for c in out)


# ── transport ─────────────────────────────────────────────────────────────────
class FakeClient:
    """Records outbound sends; stands in for the iLink HTTP client."""

    def __init__(self):
        self.sent: list[dict] = []
        self.closed = False

    async def send_message(self, *, to, text, context_token, client_id):
        self.sent.append(
            {"to": to, "text": text, "context_token": context_token, "client_id": client_id}
        )
        return {"errcode": 0}

    async def connect(self):
        return None

    async def close(self):
        self.closed = True


def _make(tmp_path, **kw) -> tuple[WeixinTransport, FakeClient, list[InboundMessage]]:
    got: list[InboundMessage] = []

    async def dispatch(msg: InboundMessage) -> None:
        got.append(msg)

    # The shipped default is deny-by-default ("allowlist" + empty list); these
    # helpers exercise normalization/send, so opt in explicitly unless the test
    # is specifically about authorization.
    kw.setdefault("dm_policy", "open")
    client = FakeClient()
    t = WeixinTransport(
        client,
        account_id="acct1",
        ctx_store=ContextTokenStore(str(tmp_path)),
        dispatch=dispatch,
        **kw,
    )
    return t, client, got


def test_transport_declares_channel_type_and_dm_capabilities(tmp_path):
    t, _, _ = _make(tmp_path)
    assert t.channel_type == "weixin"
    assert t.capabilities.max_message_chars == WEIXIN_CHUNK_LIMIT
    assert t.capabilities.threads is False  # iLink DM-only


def test_authorize_denies_everyone_when_policy_disabled(tmp_path):
    t, _, _ = _make(tmp_path, dm_policy="disabled")
    msg = InboundMessage(channel_type="weixin", user_id="u1", conversation_id="u1", text="hi")
    assert t.authorize(msg) is False


def test_authorize_allowlist_is_deny_by_default_when_empty(tmp_path):
    t, _, _ = _make(tmp_path, dm_policy="allowlist", allowed_user_ids=[])
    msg = InboundMessage(channel_type="weixin", user_id="u1", conversation_id="u1", text="hi")
    assert t.authorize(msg) is False


def test_authorize_allowlist_admits_only_listed_users(tmp_path):
    t, _, _ = _make(tmp_path, dm_policy="allowlist", allowed_user_ids=["good"])
    ok = InboundMessage(channel_type="weixin", user_id="good", conversation_id="good", text="hi")
    bad = InboundMessage(channel_type="weixin", user_id="bad", conversation_id="bad", text="hi")
    assert t.authorize(ok) is True
    assert t.authorize(bad) is False


def test_authorize_open_policy_still_requires_a_sender_id(tmp_path):
    t, _, _ = _make(tmp_path, dm_policy="open")
    anon = InboundMessage(channel_type="weixin", user_id="", conversation_id="", text="hi")
    assert t.authorize(anon) is False


def test_authorize_denies_on_an_unknown_dm_policy(tmp_path):
    """A typo'd policy must fail CLOSED, never fall through to 'open'."""
    t, _, _ = _make(tmp_path, dm_policy="opne")  # typo
    msg = InboundMessage(channel_type="weixin", user_id="u1", conversation_id="u1", text="hi")
    assert t.authorize(msg) is False


def test_transport_default_policy_is_deny_by_default(tmp_path):
    """Constructing without a policy must NOT authorize arbitrary senders."""
    got: list[InboundMessage] = []

    async def dispatch(m):
        got.append(m)

    t = WeixinTransport(
        FakeClient(),
        account_id="acct1",
        ctx_store=ContextTokenStore(str(tmp_path)),
        dispatch=dispatch,
    )
    msg = InboundMessage(channel_type="weixin", user_id="u1", conversation_id="u1", text="hi")
    assert t.authorize(msg) is False


def test_config_dm_policy_defaults_to_allowlist():
    """A fresh QR login must not expose the agent to every sender."""
    from kiro_crew.config.loader import WeixinConfig

    assert WeixinConfig().dm_policy == "allowlist"
    assert WeixinConfig().allowed_user_ids == []


def test_receive_normalizes_a_text_item_and_stores_the_context(tmp_path):
    t, _, got = _make(tmp_path)
    envelope = {
        "from_user_id": "userA",
        "msg_id": "m1",
        "context_token": "ctx-1",
        "item_list": [{"type": ITEM_TEXT, "text_item": {"text": "hello bot"}}],
    }
    asyncio.run(t.receive(envelope))
    assert len(got) == 1
    assert got[0].channel_type == "weixin"
    assert got[0].user_id == "userA"
    assert got[0].conversation_id == "userA"  # DM: peer id IS the conversation
    assert got[0].text == "hello bot"
    # context_token persisted for the reply path
    assert t._ctx.get("acct1", "userA") == "ctx-1"


def test_receive_deduplicates_repeated_message_ids(tmp_path):
    t, _, got = _make(tmp_path)
    envelope = {
        "from_user_id": "userA",
        "msg_id": "dup",
        "item_list": [{"type": ITEM_TEXT, "text_item": {"text": "once"}}],
    }
    asyncio.run(t.receive(envelope))
    asyncio.run(t.receive(envelope))
    assert len(got) == 1


def test_receive_drops_envelopes_without_a_sender_or_text(tmp_path):
    t, _, got = _make(tmp_path)
    asyncio.run(t.receive({"item_list": [{"type": ITEM_TEXT, "text_item": {"text": "x"}}]}))
    asyncio.run(t.receive({"from_user_id": "u", "item_list": []}))
    asyncio.run(t.receive("not-a-dict"))
    assert got == []


def test_receive_drops_unauthorized_senders_before_dispatch(tmp_path):
    t, _, got = _make(tmp_path, dm_policy="allowlist", allowed_user_ids=["good"])
    asyncio.run(
        t.receive(
            {
                "from_user_id": "intruder",
                "msg_id": "m2",
                "item_list": [{"type": ITEM_TEXT, "text_item": {"text": "let me in"}}],
            }
        )
    )
    assert got == []


def test_open_policy_exposes_an_authorized_peer_as_a_dashboard_target(tmp_path):
    t, _, _ = _make(tmp_path, dm_policy="open")
    asyncio.run(
        t.receive(
            {
                "from_user_id": "friend",
                "msg_id": "m-target",
                "item_list": [{"type": ITEM_TEXT, "text_item": {"text": "hello"}}],
            }
        )
    )

    assert [target.target_id for target in t.configured_targets()] == ["user:friend"]
    assert asyncio.run(t.resolve_configured_target("user:friend")) == ("friend", None)


def test_send_message_echoes_the_stored_context(tmp_path):
    t, client, _ = _make(tmp_path)
    t._ctx.set("acct1", "userA", "ctx-9")
    asyncio.run(t.send_message("userA", "hi there"))
    assert len(client.sent) == 1
    assert client.sent[0]["to"] == "userA"
    assert client.sent[0]["context_token"] == "ctx-9"
    assert client.sent[0]["client_id"]


def test_send_message_chunks_oversized_replies(tmp_path):
    t, client, _ = _make(tmp_path)
    asyncio.run(t.send_message("userA", "\n\n".join(["z" * 500] * 20)))
    assert len(client.sent) > 1
    assert all(len(c["text"]) <= WEIXIN_CHUNK_LIMIT for c in client.sent)


class RejectingClient(FakeClient):
    """Answers each send with the next scripted iLink reply; the rest succeed."""

    def __init__(self, *replies: dict):
        super().__init__()
        self._replies = list(replies)

    async def send_message(self, *, to, text, context_token, client_id):
        await super().send_message(
            to=to, text=text, context_token=context_token, client_id=client_id
        )
        if self._replies:
            reply = self._replies.pop(0)
            code = protocol_error_code(reply)
            if code is not None:
                raise WeixinSendError(EP_SEND_MESSAGE, code, reply)
        return {"errcode": 0}


def _make_rejecting(
    tmp_path, *replies: dict, token: str | None = "ctx-stale"
) -> tuple[WeixinTransport, RejectingClient]:
    client = RejectingClient(*replies)

    async def dispatch(msg: InboundMessage) -> None:
        return None

    t = WeixinTransport(
        client,
        account_id="acct1",
        ctx_store=ContextTokenStore(str(tmp_path)),
        dispatch=dispatch,
        dm_policy="open",
    )
    if token is not None:
        t._ctx.set("acct1", "userA", token)
    return t, client


#: Splits into more than one iLink message under ``WEIXIN_CHUNK_LIMIT``.
_LONG_REPLY = "\n\n".join(["z" * 1500] * 4)


@pytest.mark.parametrize("errmsg", ["", "unknown error", "Unknown Error"])
def test_send_message_retries_once_without_a_stale_context_token(tmp_path, errmsg, caplog):
    """A ``-2`` with no cause named is a context token that expired (about a day
    after the peer's last message); the same message goes out once more without it."""
    t, client = _make_rejecting(tmp_path, {"ret": -2, "errmsg": errmsg})

    with caplog.at_level("WARNING", logger="kiro_crew.weixin.transport"):
        client_id = asyncio.run(t.send_message("userA", "nudge"))

    assert [c["context_token"] for c in client.sent] == ["ctx-stale", None]
    assert [c["text"] for c in client.sent] == ["nudge", "nudge"]
    assert [c["client_id"] for c in client.sent] == [client_id, client_id]
    assert any("without the stored context_token" in r.getMessage() for r in caplog.records)
    assert t._ctx.get("acct1", "userA") is None, "the dead token is forgotten"
    fresh = ContextTokenStore(str(tmp_path))
    fresh.restore("acct1")
    assert fresh.get("acct1", "userA") is None, "and forgotten on disk too"

    asyncio.run(t.send_message("userA", "again"))
    assert [c["context_token"] for c in client.sent][2:] == [None], "no second rejection"


@pytest.mark.parametrize("errmsg", ["prepare failed", "frequency limit"])
def test_send_message_does_not_retry_a_rejection_that_names_its_cause(tmp_path, errmsg):
    """``prepare failed`` is the per-inbound send allowance used up; a retry cannot
    help, and any other named cause is not a stale token either."""
    t, client = _make_rejecting(tmp_path, {"ret": -2, "errmsg": errmsg})

    with pytest.raises(WeixinSendError) as exc:
        asyncio.run(t.send_message("userA", "nudge"))

    assert len(client.sent) == 1
    assert errmsg in str(exc.value)


def test_send_message_surfaces_a_second_rejection_with_its_errmsg(tmp_path):
    t, client = _make_rejecting(
        tmp_path, {"ret": -2, "errmsg": "unknown error"}, {"ret": -2, "errmsg": "unknown error"}
    )

    with pytest.raises(WeixinSendError) as exc:
        asyncio.run(t.send_message("userA", "nudge"))

    assert [c["context_token"] for c in client.sent] == ["ctx-stale", None]
    assert exc.value.code == -2
    assert "unknown error" in str(exc.value)


def test_send_message_without_a_stored_token_does_not_retry(tmp_path):
    """No token was attached, so there is nothing to drop: the rejection stands."""
    t, client = _make_rejecting(tmp_path, {"ret": -2, "errmsg": ""}, token=None)

    with pytest.raises(WeixinSendError):
        asyncio.run(t.send_message("userA", "nudge"))

    assert [c["context_token"] for c in client.sent] == [None]


def test_the_retry_is_refused_when_the_peer_left_the_dm_policy_during_the_send(tmp_path):
    """A reload can take the peer off the roster while the first send is in
    flight; the retry is a new send and re-decides against the live policy."""
    client = RejectingClient({"ret": -2, "errmsg": ""})

    async def dispatch(msg: InboundMessage) -> None:
        return None

    t = WeixinTransport(
        client,
        account_id="acct1",
        ctx_store=ContextTokenStore(str(tmp_path)),
        dispatch=dispatch,
        dm_policy="allowlist",
        allowed_user_ids=["userA"],
    )
    t._ctx.set("acct1", "userA", "ctx-stale")
    real_send = client.send_message

    async def send_then_revoke(**kw):
        try:
            return await real_send(**kw)
        finally:
            t.reconfigure(SimpleNamespace(dm_policy="allowlist", allowed_user_ids=[]))

    client.send_message = send_then_revoke  # type: ignore[method-assign]

    with pytest.raises(RuntimeError, match="left the DM policy before the retry"):
        asyncio.run(t.send_message("userA", "nudge"))

    assert [c["context_token"] for c in client.sent] == ["ctx-stale"], "no second send"


def test_later_parts_of_a_chunked_send_are_refused_once_the_peer_left_the_dm_policy(
    tmp_path,
):
    """The first part lands, then a reload revokes the peer: no later part goes out."""
    client = RejectingClient()

    async def dispatch(msg: InboundMessage) -> None:
        return None

    t = WeixinTransport(
        client,
        account_id="acct1",
        ctx_store=ContextTokenStore(str(tmp_path)),
        dispatch=dispatch,
        dm_policy="allowlist",
        allowed_user_ids=["userA"],
    )
    real_send = client.send_message

    async def send_then_revoke(**kw):
        await real_send(**kw)
        t.reconfigure(SimpleNamespace(dm_policy="allowlist", allowed_user_ids=[]))

    client.send_message = send_then_revoke  # type: ignore[method-assign]

    with pytest.raises(RuntimeError, match="left the DM policy during the send"):
        asyncio.run(t.send_message("userA", _LONG_REPLY))

    assert len(client.sent) == 1


def test_a_token_the_peer_refreshed_during_the_retry_is_kept(tmp_path):
    t, client = _make_rejecting(tmp_path, {"ret": -2, "errmsg": ""})

    async def refresh_mid_send():
        async def send(**kw):
            await real_send(**kw)
            t._ctx.set("acct1", "userA", "ctx-fresh")

        real_send, client.send_message = client.send_message, send  # type: ignore[method-assign]
        await t.send_message("userA", "nudge")

    asyncio.run(refresh_mid_send())

    assert t._ctx.get("acct1", "userA") == "ctx-fresh"


def test_a_chunked_send_drops_the_stale_token_once_and_for_every_later_part(tmp_path):
    t, client = _make_rejecting(tmp_path, {"ret": -2, "errmsg": ""})

    asyncio.run(t.send_message("userA", _LONG_REPLY))

    parts = [c["text"] for c in client.sent]
    assert len(parts) >= 3 and parts[0] == parts[1], "only the rejected part went out twice"
    assert [c["context_token"] for c in client.sent] == ["ctx-stale"] + [None] * (len(parts) - 1)
    assert client.sent[0]["client_id"] == client.sent[1]["client_id"]
    assert len({c["client_id"] for c in client.sent}) == len(parts) - 1


def test_a_rejection_after_the_first_part_landed_is_not_a_stale_token(tmp_path):
    """The first part went through with the token, so a later ``-2`` is something
    else (a rate limit): it is raised, not retried."""
    t, client = _make_rejecting(tmp_path, {"ret": 0}, {"ret": -2, "errmsg": ""})

    with pytest.raises(WeixinSendError):
        asyncio.run(t.send_message("userA", _LONG_REPLY))

    assert [c["context_token"] for c in client.sent] == ["ctx-stale", "ctx-stale"]


def test_resolve_conversation_is_the_peer_id(tmp_path):
    t, _, _ = _make(tmp_path)
    assert asyncio.run(t.resolve_conversation("userA")) == "userA"


def test_fetch_history_is_empty_because_ilink_has_no_paging(tmp_path):
    t, _, _ = _make(tmp_path)
    assert asyncio.run(t.fetch_history("userA")) == []


def test_gateway_home_follows_the_configured_data_home(tmp_path, monkeypatch):
    """Peer context state must live under the ACTIVE data home.

    A hardcoded expanduser() would send isolated profiles (KIROCREW_HOME, the dev
    backend, tests) to the shared default home, where they would overwrite each
    other's reply state.
    """
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "isolated"))
    from kiro_crew.config import paths as paths_mod

    resolved = paths_mod.data_home()
    assert str(tmp_path / "isolated") in str(resolved)

    # The gateway must resolve the home through the canonical helper, not a
    # hardcoded path, so overriding the data home actually moves the state.
    import kiro_crew.weixin.gateway as gw

    assert gw.data_home is paths_mod.data_home


def test_gateway_wires_the_transport_into_the_dispatcher_before_connect(tmp_path):
    """The config applier that pushes a reloaded ``weixin`` roster at the transport
    resolves it through ``dispatcher.transport`` and treats a missing holder as
    "not built yet, it will read the fresh section". That is only true while the
    transport does not exist. Once it is constructed from the boot roster, a
    revocation dispatched during the ``connect()`` await must find it wired, or
    the removed user stays authorized until the next edit or a restart.
    """
    from types import SimpleNamespace

    import kiro_crew.weixin.gateway as gw

    class _Cfg:
        class agent:
            default_agent = "kirocrew"
            approval_mode = "auto"

        class messaging:
            idle_reset_minutes = 0
            daily_reset_hour = -1
            dm_scope = "user"

    class _CtxBuilder:
        hooks = None

        def build_message(self, text, is_new, session_key, **kw):
            return (text, {})

    holder_at_connect: list[object] = []

    async def _connect(self):
        # ``_dispatch`` is the dispatcher's bound handle_message; its __self__ is
        # the dispatcher whose ``transport`` attribute the applier will read.
        holder_at_connect.append(getattr(self._dispatch.__self__, "transport", None))

    orch = SimpleNamespace(
        _weixin_enabled=True,
        _weixin_token="tok",
        _weixin_account_id="acct1",
        _weixin_home=str(tmp_path),
        _weixin_allowed_user_ids=["friend"],
        _approval_mode="auto",
        _cfg=_Cfg(),
        sessions=object(),
        ctx_builder=_CtxBuilder(),
        dashboard_state=None,
    )
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(gw.WeixinTransport, "connect", _connect)
        client = asyncio.run(gw.maybe_start_weixin(orch))

    assert client is not None, "the channel must have started"
    assert len(holder_at_connect) == 1
    assert isinstance(holder_at_connect[0], WeixinTransport)


def test_rejected_sender_does_not_get_context_persisted(tmp_path, monkeypatch):
    """An unallowlisted stranger must not be able to mutate server-side state.

    The reply-context store is a JSON file on disk; writing it before the
    authorize() check would let anyone who can message the bot grow it at will.
    """
    t, _, got = _make(tmp_path, dm_policy="allowlist", allowed_user_ids=set())
    asyncio.run(
        t.receive(
            {
                "from_user_id": "stranger",
                "msg_id": "m-denied",
                "context_token": "ctx-should-not-persist",
                "item_list": [{"type": ITEM_TEXT, "text_item": {"text": "hello?"}}],
            }
        )
    )
    assert got == []  # never dispatched
    assert not t._ctx.get("acct1", "stranger")  # and nothing persisted


def test_allowed_sender_still_gets_context_persisted(tmp_path):
    t, _, got = _make(tmp_path, dm_policy="allowlist", allowed_user_ids={"friend"})
    asyncio.run(
        t.receive(
            {
                "from_user_id": "friend",
                "msg_id": "m-ok",
                "context_token": "ctx-keep",
                "item_list": [{"type": ITEM_TEXT, "text_item": {"text": "hi"}}],
            }
        )
    )
    assert len(got) == 1
    assert t._ctx.get("acct1", "friend") == "ctx-keep"


def test_a_mid_response_options_mention_never_deletes_the_body():
    """Regression: a non-trailing "[OPTIONS:" must not swallow the body.

    The hand-rolled MULTILINE|DOTALL pattern let ``.*?`` span newlines, so an
    ``[OPTIONS:`` quoted mid-answer matched a ``]`` further down and everything
    between was silently deleted from the user's reply. The shared
    OPTIONS_RE_TRAILER anchors to end-of-string instead.
    """
    body = (
        "The dashboard renders `[OPTIONS: a | b]` as tappable chips.\n"
        "Important paragraph that must survive.\n"
        "A list: [1] first [2] second\n"
    )
    from kiro_crew.messaging.renderer import render_options_as_text
    from kiro_crew.weixin.transport import WEIXIN_CAPABILITIES

    out = render_options_as_text(body + "\n[OPTIONS: Keep | Discard]", WEIXIN_CAPABILITIES)
    assert "Important paragraph that must survive." in out
    assert "[1] first [2] second" in out
    assert "Keep | Discard" not in out
    # The trailer's own choices still reach the user, now as numbered lines.
    assert out.endswith("1. Keep\n2. Discard")


def test_poll_loop_backs_off_on_ret_keyed_session_expiry(tmp_path, monkeypatch):
    """A `ret`-keyed error must hit a backoff, not re-poll immediately.

    getupdates reports failure as ``ret`` (not ``errcode``) and returns HTTP 200,
    so reading only ``errcode`` let session-expiry / rate-limit responses fall
    through every backoff branch into a zero-delay re-poll — an unbounded hot
    loop against an API that limits (and can ban) the account.
    """
    t, client, _ = _make(tmp_path)
    sleeps: list[float] = []

    async def fake_sleep(d):
        sleeps.append(d)
        t._running = False  # stop after the first backoff

    async def expired(_buf):
        return {"ret": -14}

    client.get_updates = expired  # type: ignore[assignment]
    monkeypatch.setattr("kiro_crew.weixin.transport.asyncio.sleep", fake_sleep)
    t._running = True
    asyncio.run(t._poll_loop())
    assert sleeps == [600]  # the long session-expiry pause, not a spin


def test_an_expired_session_flips_the_badge_off_once_and_back_on_after_login(tmp_path, monkeypatch):
    """Inbound is dead while iLink answers -14, so the badge must not say connected.

    It flips off once for the whole streak, not on every 10-minute retry, and
    back on with the first poll that answers without an error. A client-side
    timeout is no answer, so it leaves the badge off.
    """
    t, client, _ = _make(tmp_path)
    states: list[tuple[bool, str]] = []
    polls: list[int] = []
    t.on_state_change = lambda connected, error: (
        states.append((connected, error)),
        polls.append(len(polls_done)),
    )
    polls_done: list[int] = []
    replies = [{"ret": -14}, {"ret": -14}, {"ret": 0, "msgs": [], "_timed_out": True}, {"msgs": []}]

    async def fake_sleep(_d):
        return None

    async def poll(_buf):
        polls_done.append(1)
        if not replies:
            t._running = False
            return {"msgs": []}
        return replies.pop(0)

    client.get_updates = poll  # type: ignore[assignment]
    monkeypatch.setattr(
        "kiro_crew.weixin.transport.asyncio.sleep", fake_sleep
    )  # flake-ok: skips the 600s backoff
    t._running = True
    asyncio.run(t._poll_forever())
    assert [c for c, _ in states] == [False, True]
    assert "session expired" in states[0][1]
    assert states[1] == (True, "")
    # Off on the first -14; back on only with the fourth poll, not the timeout.
    assert polls == [1, 4]


def test_poll_loop_backs_off_on_ret_keyed_rate_limit(tmp_path, monkeypatch):
    t, client, _ = _make(tmp_path)
    sleeps: list[float] = []

    async def fake_sleep(d):
        sleeps.append(d)
        t._running = False

    async def limited(_buf):
        return {"ret": -2}

    client.get_updates = limited  # type: ignore[assignment]
    monkeypatch.setattr("kiro_crew.weixin.transport.asyncio.sleep", fake_sleep)
    t._running = True
    asyncio.run(t._poll_loop())
    assert sleeps == [30]


def test_poll_loop_backs_off_on_an_unknown_error_code(tmp_path, monkeypatch):
    """Unknown nonzero codes must back off too, or they spin the same way."""
    t, client, _ = _make(tmp_path)
    sleeps: list[float] = []

    async def fake_sleep(d):
        sleeps.append(d)
        t._running = False

    async def weird(_buf):
        return {"ret": -999}

    client.get_updates = weird  # type: ignore[assignment]
    monkeypatch.setattr("kiro_crew.weixin.transport.asyncio.sleep", fake_sleep)
    t._running = True
    asyncio.run(t._poll_loop())
    assert sleeps and sleeps[0] > 0


def test_closing_the_client_handle_stops_the_transport_poll_loop(tmp_path):
    """The gateway's channel handle is the ``WeixinClient``, and a channel restart
    or shutdown closes only that. The long-poll belongs to the transport, so a
    close that shut just the HTTP session left the loop re-polling a closed
    session forever beside the replacement channel."""

    async def scenario() -> None:
        client = WeixinClient(token="t", base_url="https://example.invalid")
        polling = asyncio.Event()

        async def hold_the_poll(_buf):
            polling.set()
            await asyncio.Event().wait()

        client.get_updates = hold_the_poll  # type: ignore[method-assign]
        t = WeixinTransport(
            client,
            account_id="acct1",
            ctx_store=ContextTokenStore(str(tmp_path)),
            dm_policy="open",
        )
        await t.connect()
        poll_task = t._poll_task
        assert poll_task is not None
        try:
            await await_until(polling, what="the poll to start")
            await await_until(asyncio.ensure_future(client.close()), what="client.close()")
            assert poll_task.done()
            assert client._session.closed
            await await_until(asyncio.ensure_future(client.close()), what="a second close")
        finally:
            poll_task.cancel()
            await asyncio.gather(poll_task, return_exceptions=True)

    asyncio.run(scenario())


def test_a_bounded_close_does_not_cut_the_poll_cleanup_short(tmp_path):
    """A channel restart bounds ``close()`` and cancels it at the bound. The poll
    may still be finishing an inline turn by then, and that turn's cleanup is what
    hands the session permit back: a second cancellation reaching it skips the
    release and leaves the conversation busy until the gateway restarts."""

    async def scenario() -> None:
        client = WeixinClient(token="t", base_url="https://example.invalid")
        polling = asyncio.Event()
        cleaning = asyncio.Event()
        may_finish = asyncio.Event()
        released = asyncio.Event()

        async def poll_then_clean_up(_buf):
            polling.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cleaning.set()
                await may_finish.wait()
                released.set()
                raise

        client.get_updates = poll_then_clean_up  # type: ignore[method-assign]
        t = WeixinTransport(
            client,
            account_id="acct1",
            ctx_store=ContextTokenStore(str(tmp_path)),
            dm_policy="open",
        )
        await t.connect()
        poll_task = t._poll_task
        assert poll_task is not None
        try:
            await await_until(polling, what="the poll to start")
            closing = asyncio.ensure_future(client.close())
            await await_until(cleaning, what="the poll cleanup to start")
            closing.cancel()  # the restart's bound on close() expires
            await await_until(
                asyncio.ensure_future(asyncio.gather(closing, return_exceptions=True)),
                what="the cancelled close() to return",
            )
            may_finish.set()
            await await_until(released, what="the poll cleanup to finish")
        finally:
            may_finish.set()
            poll_task.cancel()
            await await_until(
                asyncio.ensure_future(asyncio.gather(poll_task, return_exceptions=True)),
                what="the poll to stop",
            )

    asyncio.run(scenario())


def test_outbound_message_shape_marks_bot_and_finished():
    # Guards the iLink contract the send path depends on.
    assert MSG_TYPE_BOT == 2
    assert MSG_STATE_FINISH == 2
    assert ITEM_TEXT == 1


# ── protocol-level error detection ────────────────────────────────────────────
def testprotocol_error_code_treats_zero_and_absent_as_success():
    assert protocol_error_code({}) is None
    assert protocol_error_code({"errcode": 0}) is None
    assert protocol_error_code({"ret": 0}) is None
    assert protocol_error_code({"errcode": 0, "ret": 0, "msgs": []}) is None


def testprotocol_error_code_detects_either_key():
    assert protocol_error_code({"errcode": -2}) == -2
    assert protocol_error_code({"ret": -14}) == -14


def test_send_message_raises_on_a_rejected_message(tmp_path):
    """A 200 with nonzero errcode means NOT delivered — must not look like success.

    Regression: the renderer/dispatcher would otherwise persist a reply the user
    never received.
    """
    client = WeixinClient(token="t", account_id="acct1")

    async def fake_post(endpoint, payload, *, timeout_ms):
        return {"errcode": -2, "errmsg": "frequency limit"}

    client._post = fake_post  # type: ignore[assignment]

    async def go():
        with pytest.raises(WeixinSendError) as exc:
            await client.send_message(to="userA", text="hi", context_token=None, client_id="c1")
        assert exc.value.code == -2
        assert exc.value.errmsg == "frequency limit"
        assert "code=-2" in str(exc.value) and "frequency limit" in str(exc.value)

    asyncio.run(go())


def test_send_message_returns_the_payload_on_success():
    client = WeixinClient(token="t", account_id="acct1")

    async def fake_post(endpoint, payload, *, timeout_ms):
        return {"errcode": 0, "msg_id": "m1"}

    client._post = fake_post  # type: ignore[assignment]
    out = asyncio.run(
        client.send_message(to="userA", text="hi", context_token="ctx", client_id="c1")
    )
    assert out["msg_id"] == "m1"


def test_receive_persists_the_context_off_the_event_loop(tmp_path, monkeypatch):
    """The store rewrites a JSON file; doing it inline would stall the poll loop."""
    import kiro_crew.weixin.transport as mod

    calls: list[tuple] = []
    real_to_thread = mod.asyncio.to_thread

    async def spy(fn, *args):
        calls.append(args)
        return await real_to_thread(fn, *args)

    monkeypatch.setattr(mod.asyncio, "to_thread", spy)
    t, _, got = _make(tmp_path)
    asyncio.run(
        t.receive(
            {
                "from_user_id": "userA",
                "msg_id": "m9",
                "context_token": "ctx-off-loop",
                "item_list": [{"type": ITEM_TEXT, "text_item": {"text": "hi"}}],
            }
        )
    )
    assert calls == [("acct1", "userA", "ctx-off-loop")]
    assert t._ctx.get("acct1", "userA") == "ctx-off-loop"
    assert len(got) == 1

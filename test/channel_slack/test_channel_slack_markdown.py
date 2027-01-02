"""The Slack channel server posts a bot's text as a Block Kit ``markdown`` block.

Each test runs the real server's tools against the fake Slack on loopback
(``scripts/channel_slack/fake_slack.py``) and reads back what the fake stored.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anyio
import pytest

from kiro_crew.slack import no_stream_reply
from kirocrew_channel_slack import markdown as slack_md
from kirocrew_channel_slack.server import create_server

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "channel_slack"))
from fake_slack import FakeSlack, serve  # noqa: E402

TABLE = "## Moves\n\n| Team | Day |\n| ---- | --- |\n| Design | Monday |"


@pytest.fixture
def slack() -> Iterator[tuple[FakeSlack, Any]]:
    fake = FakeSlack("xoxb-fake")
    srv = serve(fake)
    mcp = create_server(
        {
            "SLACK_API_BASE": fake.base + "/api/",
            "SLACK_BOT_TOKEN": "xoxb-fake",
            "CHANNEL_ACTION_KEYS": json.dumps({"act": "momo"}),
            "CHANNEL_EVENT_KEYS": json.dumps({"ev": "momo"}),
        }
    )
    _set_posting(mcp, True)
    try:
        yield fake, mcp
    finally:
        srv.shutdown()
        srv.server_close()


def _call(mcp: Any, tool: str, **args: Any) -> dict[str, Any]:
    ctx = SimpleNamespace(headers={"authorization": "Bearer act"})
    fn = mcp._tool_manager.get_tool(tool).fn
    return anyio.run(lambda: fn(ctx, **args))


def _set_posting(mcp: Any, allowed: bool) -> None:
    ctx = SimpleNamespace(headers={"authorization": "Bearer ev"})
    fn = mcp._tool_manager.get_tool("set_posting").fn
    anyio.run(lambda: fn(ctx, allowed=allowed))


def _posted(fake: FakeSlack) -> list[dict[str, Any]]:
    return [m for m in fake.messages if m["user"] == "UBOT"]


def test_a_table_is_posted_as_a_markdown_block_with_the_text_as_fallback(slack) -> None:
    fake, mcp = slack
    _call(mcp, "send_message", conversation="C1", text=TABLE)
    _call(mcp, "reply_in_thread", conversation="C1", thread_id="1.0", text=TABLE)
    top, reply = _posted(fake)
    for m in (top, reply):
        assert m["blocks"] == [{"type": "markdown", "text": TABLE}]
        assert m["text"] == TABLE
    assert reply["thread_ts"] == "1.0"


def test_format_mrkdwn_posts_classic_text_with_no_blocks(slack) -> None:
    fake, mcp = slack
    _call(mcp, "send_message", conversation="C1", text="*bold*", format="mrkdwn")
    assert _posted(fake)[0]["blocks"] is None
    assert _posted(fake)[0]["text"] == "*bold*"


def test_an_unknown_format_is_refused(slack) -> None:
    fake, mcp = slack
    with pytest.raises(Exception, match="format must be one of"):
        _call(mcp, "send_message", conversation="C1", text="x", format="html")
    assert _posted(fake) == []


def test_a_text_past_the_block_cap_is_posted_as_several_messages(slack) -> None:
    fake, mcp = slack
    line = "x" * 99 + "\n"
    text = line * 250  # 25,000 characters
    out = _call(mcp, "reply_in_thread", conversation="C1", thread_id="1.0", text=text)
    posted = _posted(fake)
    assert len(posted) == 3 and out["message_ids"] == [m["ts"] for m in posted]
    assert out["message_id"] == posted[0]["ts"]
    assert "".join(m["blocks"][0]["text"] for m in posted) == text
    for m in posted:
        assert len(m["blocks"][0]["text"]) <= slack_md.MARKDOWN_MAX
        assert m["text"] == m["blocks"][0]["text"] and m["thread_ts"] == "1.0"


def test_slack_tokens_reach_the_block_unchanged(slack) -> None:
    # Real Slack renders each of these in a markdown block as it does in mrkdwn
    # (a user, a channel and a link element; checked live), so none is rewritten.
    fake, mcp = slack
    text = "<@W0177LYHHB9> see <#C123> and <https://x.example/a|the [plan]>, `<https://k|v>`"
    _call(mcp, "send_message", conversation="C1", text=text)
    assert _posted(fake)[0]["blocks"][0]["text"] == text
    assert _posted(fake)[0]["text"] == text


@pytest.mark.parametrize("fmt", slack_md.FORMATS)
def test_a_channel_or_group_ping_is_broken_in_a_post_and_in_an_edit(slack, fmt: str) -> None:
    fake, mcp = slack
    pings = "<!channel> <!here|here> <!Everyone> <!subteam^S012AB> `<!here>`"
    kept = " <@U1> (?<!channel) <!DOCTYPE html>"
    _call(mcp, "send_message", conversation="C1", text=pings + kept, format=fmt)
    mid = _call(mcp, "send_message", conversation="C1", text="draft")["message_id"]
    _call(mcp, "update_message", conversation="C1", message_id=mid, text=pings + kept, format=fmt)
    for m in _posted(fake):
        sent = [m["text"], *(b["text"] for b in m["blocks"] or [])]
        assert len(sent) == (2 if fmt == "markdown" else 1)
        assert set(sent) == {pings.replace("<!", "<\u200b!") + kept}
    # The built-in reply path breaks the same tokens.
    assert slack_md._BROADCAST_TOKEN == no_stream_reply._BROADCAST_TOKEN


def test_an_edit_keeps_the_markdown_block_and_mrkdwn_drops_it(slack) -> None:
    fake, mcp = slack
    mid = _call(mcp, "send_message", conversation="C1", text="draft")["message_id"]
    _call(mcp, "update_message", conversation="C1", message_id=mid, text=TABLE)
    assert _posted(fake)[0]["blocks"] == [{"type": "markdown", "text": TABLE}]
    assert _posted(fake)[0]["text"] == TABLE
    _call(mcp, "update_message", conversation="C1", message_id=mid, text="*x*", format="mrkdwn")
    assert _posted(fake)[0]["blocks"] == [] and _posted(fake)[0]["text"] == "*x*"


def test_an_edit_past_the_block_cap_goes_out_as_mrkdwn_text() -> None:
    tail = "y" * slack_md.MARKDOWN_MAX
    body = slack_md.update_body("**Done** [docs](https://d.example)\n" + tail, "markdown")
    assert body == {"text": "**Done** <https://d.example|docs>\n" + tail, "blocks": []}
    # mrkdwn is the caller's own text, sent as it is.
    assert slack_md.update_body("**x**", "mrkdwn") == {"text": "**x**", "blocks": []}


def test_a_block_slack_refuses_is_posted_as_its_text(
    slack, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, mcp = slack
    real_api = fake.api

    def refuse_blocks(method: str, a: dict[str, Any]) -> dict[str, Any]:
        if a.get("blocks"):
            return {"ok": False, "error": "invalid_blocks"}
        return real_api(method, a)

    monkeypatch.setattr(fake, "api", refuse_blocks)
    _call(mcp, "send_message", conversation="C1", text=TABLE)
    assert _posted(fake)[0]["text"] == TABLE and _posted(fake)[0]["blocks"] is None


def test_a_cut_falls_between_paragraphs() -> None:
    paras = ["p%d " % n + "w" * 40 + "\n\n" for n in range(6)]
    parts = slack_md.split("".join(paras), limit=100)
    assert "".join(p for p, _ in parts) == "".join(paras)
    assert all(p.startswith("p") and p.endswith("\n\n") for p, _ in parts)


def test_a_code_fence_is_never_cut() -> None:
    fence = "```python\n" + "x = 1\n" * 10 + "```\n"
    text = "intro " + "w" * 60 + "\n\n" + fence + "after\n"
    parts = slack_md.split(text, limit=100)
    assert "".join(p for p, _ in parts) == text
    assert any(p.startswith(fence) for p, _ in parts)
    assert all(p.count("```") % 2 == 0 for p, _ in parts)


def test_a_table_is_never_cut() -> None:
    table = "| a | b |\n| - | - |\n" + "| 1 | 2 |\n" * 8
    text = "intro " + "w" * 60 + "\n\n" + table + "\nafter\n"
    # The table and its blank line are 101 characters, so it goes alone, blank line dropped.
    assert slack_md.split(text, limit=100) == [
        ("intro " + "w" * 60 + "\n\n", True),
        (table, True),
        ("after\n", True),
    ]


def test_a_fence_past_the_cap_is_closed_and_reopened_in_each_part() -> None:
    fence = "```sh\n" + "echo hello world\n" * 20 + "```\n"
    parts = slack_md.split(fence, limit=100)
    assert len(parts) > 1
    for part, block in parts:
        assert block and len(part) <= 100
        assert part.startswith("```sh\n") and part.endswith("\n```\n")
    body = "".join(p[len("```sh\n") : -len("```\n")] for p, _ in parts)
    assert body == "echo hello world\n" * 20


def test_a_table_past_the_cap_is_posted_as_text_cut_at_rows(slack) -> None:
    fake, mcp = slack
    table = "| a | b |\n| - | - |\n" + ("| " + "v" * 100 + " | 2 |\n") * 150
    _call(mcp, "send_message", conversation="C1", text="before\n\n" + table + "\nafter")
    posted = _posted(fake)
    assert [m["text"] for m in posted][0] == "before\n\n"
    rows = [m for m in posted if m["text"].startswith("|")]
    assert len(rows) == 2 and all(m["blocks"] is None for m in rows)
    assert all(m["text"].endswith("|\n") for m in rows)
    assert "".join(m["text"] for m in rows) == table
    assert posted[-1]["text"] == "after" and posted[-1]["blocks"]


def test_a_fence_whose_opening_line_alone_passes_the_cap_is_kept() -> None:
    text = "```" + "x" * 150
    assert "".join(p for p, _ in slack_md.split(text, limit=100)) == text


def test_a_fence_cut_in_parts_keeps_its_blank_lines() -> None:
    body = "x" * 11978 + "\n" * 10 + "y" * 30 + "\n"
    parts = slack_md.split("```text\n" + body + "```\n")
    assert len(parts) == 2
    assert "".join(p[len("```text\n") : -len("```\n")] for p, _ in parts) == body


def test_a_fence_with_a_huge_opening_line_is_not_repeated_into_many_posts() -> None:
    text = "```" + "x" * 12000 + "\n" + "z" * 100 + "\n```\n"
    parts = slack_md.split(text)
    assert len(parts) == 2 and "".join(p for p, _ in parts) == text
    assert all(len(p) <= slack_md.MARKDOWN_MAX for p, _ in parts)


def test_a_fence_closes_only_on_a_bare_marker_line() -> None:
    fence = "~~~text\n" + "a\n" * 7000 + "~~~literal\n**kept**\n~~~\n"
    parts = slack_md.split(fence)
    assert sum(p.count("~~~literal") for p, _ in parts) == 1
    assert "**kept**" in slack_md.to_mrkdwn(parts[-1][0])


def test_a_markdown_link_in_angle_brackets_becomes_a_slack_link() -> None:
    md = "[draft](<https://e.example/draft).pdf>)"
    assert slack_md.to_mrkdwn(md) == "<https://e.example/draft).pdf|draft>"


def test_a_text_only_edit_clears_the_old_blocks_even_where_slack_would_keep_them(slack) -> None:
    fake, mcp = slack
    mid = _call(mcp, "send_message", conversation="C1", text=TABLE)["message_id"]
    _call(mcp, "update_message", conversation="C1", message_id=mid, text="*x*", format="mrkdwn")
    assert _posted(fake)[0]["blocks"] == []


def test_a_long_line_with_no_break_posts_no_empty_message() -> None:
    parts = slack_md.split("x" * 250, limit=100)
    assert [len(p) for p, _ in parts] == [100, 100, 50]


def test_an_open_fence_keeps_its_trailing_blank_lines() -> None:
    text = "```\n" + "a\n" * 60 + "\n\n"
    body = "".join(p[len("```\n") : -len("```\n")] for p, _ in slack_md.split(text, limit=100))
    assert body == "a\n" * 60 + "\n\n"


def test_a_split_post_that_fails_partway_names_the_parts_already_posted(
    slack, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, mcp = slack
    real_api = fake.api
    seen: list[int] = []

    def fail_second(method: str, a: dict[str, Any]) -> dict[str, Any]:
        if method == "chat.postMessage":
            seen.append(1)
            if len(seen) == 2:
                return {"ok": False, "error": "is_archived"}
        return real_api(method, a)

    monkeypatch.setattr(fake, "api", fail_second)
    with pytest.raises(Exception, match=r"is_archived; parts 1-1 of 3 were posted first") as err:
        _call(mcp, "send_message", conversation="C1", text=("x" * 99 + "\n") * 250)
    assert len(_posted(fake)) == 1 and _posted(fake)[0]["ts"] in str(err.value)


def test_a_fence_cut_in_parts_keeps_a_whitespace_only_last_line() -> None:
    body = "x" * 11980 + "\n" + " " * 8 + "\n"
    parts = slack_md.split("```text\n" + body + "```\n")
    assert "".join(p[len("```text\n") : -len("```\n")] for p, _ in parts) == body


def test_an_indented_backtick_line_does_not_close_a_fence() -> None:
    fence = "```text\n" + "a\n" * 7000 + "    ```\n**kept**\n```\n"
    parts = slack_md.split(fence)
    assert sum(p.count("    ```\n") for p, _ in parts) == 1
    assert all(p.startswith("```text\n") and p.endswith("```\n") for p, _ in parts)


def test_a_leading_blank_line_posts_no_empty_message() -> None:
    parts = slack_md.split("\n" + "x" * 120, limit=100)
    assert all(p.strip() for p, _ in parts)


def test_a_split_post_stops_when_posting_is_revoked_between_parts(
    slack, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, mcp = slack
    real_api = fake.api

    def revoke_after_first(method: str, a: dict[str, Any]) -> dict[str, Any]:
        r = real_api(method, a)
        if method == "chat.postMessage":
            _set_posting(mcp, False)
        return r

    monkeypatch.setattr(fake, "api", revoke_after_first)
    with pytest.raises(Exception, match=r"does not let this bot.*parts 1-1 of 3 were posted"):
        _call(mcp, "send_message", conversation="C1", text=("x" * 99 + "\n") * 250)
    assert len(_posted(fake)) == 1


def test_a_fence_with_a_code_line_too_long_for_a_part_goes_out_as_exact_text() -> None:
    fence = '```json\n{"k": "' + "v" * 13000 + '"}\n```\n'
    parts = slack_md.split(fence)
    assert all(not block for _, block in parts)
    assert "".join(p for p, _ in parts) == fence


def test_a_refused_block_is_not_retried_once_posting_is_revoked(
    slack, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, mcp = slack
    real_api = fake.api

    def refuse_then_revoke(method: str, a: dict[str, Any]) -> dict[str, Any]:
        if a.get("blocks"):
            _set_posting(mcp, False)
            return {"ok": False, "error": "invalid_blocks"}
        return real_api(method, a)

    monkeypatch.setattr(fake, "api", refuse_then_revoke)
    with pytest.raises(Exception, match="does not let this bot use this channel now"):
        _call(mcp, "send_message", conversation="C1", text=TABLE)
    assert _posted(fake) == []


def test_an_edit_is_not_sent_once_posting_is_revoked_during_its_lookup(
    slack, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In a direct message the server asks Slack about the message before the edit."""
    fake, mcp = slack
    own = _call(mcp, "send_message", conversation="D1", text="one")["message_id"]
    real_api = fake.api

    def revoke_on_lookup(method: str, a: dict[str, Any]) -> dict[str, Any]:
        if method == "conversations.replies":
            _set_posting(mcp, False)
        return real_api(method, a)

    monkeypatch.setattr(fake, "api", revoke_on_lookup)
    with pytest.raises(Exception, match="does not let this bot use this channel now"):
        _call(mcp, "update_message", conversation="D1", message_id=own, text="two")
    assert [m["text"] for m in _posted(fake)] == ["one"]


def test_a_cut_fence_goes_out_exactly_as_cut_with_no_prose_rewrite(slack) -> None:
    fake, mcp = slack
    fence = '```json\n{"k": "' + "v" * 13000 + '"}\n**kw** ~~x~~ [a](https://a.example)\n```\n'
    _call(mcp, "send_message", conversation="C1", text=fence)
    posted = _posted(fake)
    assert all(m["blocks"] is None for m in posted)
    assert "".join(m["text"] for m in posted) == fence


def test_a_markdown_link_with_balanced_parentheses_becomes_a_slack_link() -> None:
    assert slack_md.to_mrkdwn("[Draft](https://e.example/Draft_(2026).pdf)") == (
        "<https://e.example/Draft_(2026).pdf|Draft>"
    )


def test_a_grant_revoked_during_the_conversation_check_stops_the_next_part(
    slack, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kirocrew_channel_kit.guard import Guard

    fake, mcp = slack
    posting = next(m for m in mcp.middleware if isinstance(m, Guard)).posting

    async def revoke_while_checking(conversation: str) -> bool:
        posting.allowed.discard("momo")
        return True

    monkeypatch.setattr(posting, "conversation_ok", revoke_while_checking)
    with pytest.raises(Exception, match=r"does not let this bot.*parts 1-1 of 3"):
        _call(mcp, "send_message", conversation="C1", text=("x" * 99 + "\n") * 250)
    assert len(_posted(fake)) == 1


def test_a_leading_blank_line_in_a_refenced_fence_adds_no_blank_line() -> None:
    opener = "```\n"
    budget = 100 - len(opener) - len("```\n") - 1
    body = "\n" + "y" * (budget - 1) + "\nz\n"
    parts = slack_md.split(opener + body + "```\n", limit=100)
    assert "".join(p[len(opener) : -len("```\n")] for p, _ in parts) == body


def test_a_fallback_link_label_escapes_slack_markup() -> None:
    assert slack_md.to_mrkdwn("[Latency > 1 s & <x>](https://e.example/r)") == (
        "<https://e.example/r|Latency &gt; 1 s &amp; &lt;x&gt;>"
    )


def test_a_fence_that_cannot_be_refenced_goes_out_as_plain_text() -> None:
    text = "```" + "x" * 12000 + "\n**literal**\n```\n"
    parts = slack_md.split(text)
    assert all(not block for _, block in parts)
    assert "".join(p for p, _ in parts) == text


@pytest.mark.parametrize("still_allowed", [True, False])
def test_a_rate_limited_post_is_retried_only_while_posting_is_allowed(still_allowed: bool) -> None:
    from kirocrew_channel_slack.server import SlackApi

    sent: list[str] = []
    api = SlackApi(SimpleNamespace())  # type: ignore[arg-type]

    def post(method: str, body: dict[str, Any]) -> dict[str, Any]:
        sent.append(method)
        if len(sent) == 1:
            return {"ok": False, "error": "ratelimited", "retry_after": "0"}
        return {"ok": True, "ts": "2.0"}

    api._post = post  # type: ignore[method-assign]

    async def may() -> bool:
        return still_allowed

    async def call() -> Any:
        return await api.web_call("chat.postMessage", may, channel="C1", text="x")

    if still_allowed:
        assert anyio.run(call)["ts"] == "2.0" and len(sent) == 2
    else:
        with pytest.raises(Exception, match="does not let this bot use this channel now"):
            anyio.run(call)
        assert len(sent) == 1


@pytest.mark.parametrize(
    "wait", ["\u00b2", "9" * 5000, "abc"], ids=["superscript-two", "5000-digits", "letters"]
)
def test_an_unusable_retry_after_waits_the_default(
    monkeypatch: pytest.MonkeyPatch, wait: str
) -> None:
    # "\u00b2" passes ``str.isdigit`` and ``int`` refuses it, as it refuses 4300+ digits.
    from kirocrew_channel_slack import server as slack_server
    from kirocrew_channel_slack.server import SlackApi

    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    monkeypatch.setattr(slack_server.anyio, "sleep", sleep)  # flake-ok: delay recorder, no clock
    replies = [
        {"ok": False, "error": "ratelimited", "retry_after": wait},
        {"ok": True, "ts": "2.0"},
    ]
    api = SlackApi(SimpleNamespace())  # type: ignore[arg-type]
    api._post = lambda m, b: replies.pop(0)  # type: ignore[method-assign]
    try:
        result = anyio.run(lambda: api.web_call("chat.postMessage", channel="C1", text="x"))
    except ValueError as exc:
        pytest.fail(f"an unusable Retry-After raised {exc!r}")
    assert result["ts"] == "2.0"
    assert slept == [1]


def test_a_post_whose_connection_drops_is_not_resent_once_posting_is_revoked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kirocrew_channel_slack import server as slack_server
    from kirocrew_channel_slack.server import SlackApi

    monkeypatch.setattr(slack_server.anyio, "sleep", lambda s: anyio.lowlevel.checkpoint())
    sent: list[str] = []
    api = SlackApi(SimpleNamespace())  # type: ignore[arg-type]
    api._post = lambda m, b: sent.append(m) or {"ok": False, "error": "URLError"}  # type: ignore[method-assign]

    async def may() -> bool:
        return False

    with pytest.raises(Exception, match="does not let this bot use this channel now"):
        anyio.run(lambda: api.web_call("chat.postMessage", may, channel="C1", text="x"))
    assert sent == ["chat.postMessage"]


def test_the_fallback_rewrites_only_markdown_links(slack) -> None:
    fake, mcp = slack
    md = (
        "## Done **now**: see [Slack docs](https://docs.slack.dev) ~~old~~\n\n"
        "| a | b |\n| - | - |\n| 2**10 | https://x.example/**/y |"
    )
    _call(mcp, "send_message", conversation="C1", text=md)
    m = _posted(fake)[0]
    assert m["blocks"][0]["text"] == md
    assert m["text"] == md.replace(
        "[Slack docs](https://docs.slack.dev)", "<https://docs.slack.dev|Slack docs>"
    )


@pytest.mark.parametrize(
    "code",
    [
        "~~~python\nx = [k](https://k.example)\n~~~\n",
        "````md\n```\n[k](https://k.example)\n```\n````\n",
        "``a ` [k](https://k.example) b``",
        "  ```\n[k](https://k.example) in an unclosed fence\n",
    ],
)
def test_the_fallback_leaves_links_in_every_markdown_code_form_alone(code: str) -> None:
    assert slack_md.to_mrkdwn("see [docs](https://d.example)\n" + code) == (
        "see <https://d.example|docs>\n" + code
    )


def test_a_backtick_run_with_no_closer_is_literal() -> None:
    assert slack_md.to_mrkdwn("`` x [l](https://e.example) `") == "`` x <https://e.example|l> `"


def test_a_pipe_in_a_fallback_link_url_is_encoded() -> None:
    assert slack_md.to_mrkdwn("[q](https://e.example/?a=1|2)") == ("<https://e.example/?a=1%7C2|q>")


def test_a_cut_fence_is_posted_with_slack_markup_off() -> None:
    fence = '```json\n{"k": "' + "v" * 13000 + '", "s": "*pending*"}\n```\n'
    parts = slack_md.bodies(fence, "markdown")
    assert all(b == {"text": b["text"], "mrkdwn": False} for b in parts)
    assert "".join(b["text"] for b in parts) == fence

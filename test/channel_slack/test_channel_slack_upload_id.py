"""``upload_file`` returns the id of the message Slack posted, for ``update_message``.

Each test runs the real server's tools against the fake Slack on loopback, whose
``files.info`` names the message late, as real Slack does.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from typing import Any

import anyio
import pytest

from kiro_crew.testing.wait import default_timeout
from kirocrew_channel_slack import files as slack_files
from kirocrew_channel_slack import server as slack_server
from kirocrew_channel_slack.server import create_server

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "channel_slack"))
from fake_slack import FakeSlack, serve  # noqa: E402

Start = Callable[..., Any]


@pytest.fixture
def slack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[FakeSlack, Start]]:
    monkeypatch.setattr(slack_files, "gated_read", lambda gate, bot, target, cap: (target, b"d"))
    monkeypatch.setattr(slack_files, "SHARE_POLL_S", 0)
    monkeypatch.setattr(slack_files, "SHARE_WAIT_S", default_timeout())
    fake = FakeSlack("xoxb-fake")
    srv = serve(fake)

    def start(**env: str) -> Any:
        mcp = create_server(
            {
                "SLACK_API_BASE": fake.base + "/api/",
                "SLACK_BOT_TOKEN": "xoxb-fake",
                "CHANNEL_ACTION_KEYS": json.dumps({"act": "momo"}),
                "CHANNEL_EVENT_KEYS": json.dumps({"ev": "momo"}),
                "CHANNEL_WORK_DIRS": json.dumps({"momo": str(tmp_path)}),
                "CHANNEL_FILE_GATE": json.dumps({"argv": [sys.executable], "env": {}}),
                **env,
            }
        )
        ctx = SimpleNamespace(headers={"authorization": "Bearer ev"})
        anyio.run(lambda: mcp._tool_manager.get_tool("set_posting").fn(ctx, allowed=True))
        return mcp

    try:
        yield fake, start
    finally:
        srv.shutdown()
        srv.server_close()


def _call(mcp: Any, tool: str, **args: Any) -> dict[str, Any]:
    ctx = SimpleNamespace(headers={"authorization": "Bearer act"})
    return anyio.run(lambda: mcp._tool_manager.get_tool(tool).fn(ctx, **args))


def _uploads(fake: FakeSlack) -> int:
    return sum(e["method"] == "files.completeUploadExternal" for e in fake.file_log)


def test_a_channel_ping_in_the_comment_is_broken(slack: tuple[FakeSlack, Start]) -> None:
    fake, start = slack
    _call(start(), "upload_file", conversation="C1", path="a.txt", comment="see <!here>")
    (post,) = fake.messages
    assert post["text"] == "see <\u200b!here>"


@pytest.mark.parametrize("lag", [0, 3])
@pytest.mark.parametrize(
    ("conversation", "thread", "comment"),
    [("C1", "", "v1"), ("G1", "", "v1"), ("D1", "", "v1"), ("C1", "1.0", "v1"), ("C1", "", "")],
)
def test_the_returned_id_edits_the_post(
    slack: tuple[FakeSlack, Start], conversation: str, thread: str, comment: str, lag: int
) -> None:
    fake, start = slack
    fake.share_lag = lag
    mcp = start()
    out = _call(
        mcp,
        "upload_file",
        conversation=conversation,
        path="a.txt",
        thread_id=thread,
        comment=comment,
    )
    _call(
        mcp,
        "update_message",
        conversation=conversation,
        message_id=out["message_id"],
        text="v2",
    )
    (post,) = fake.messages
    assert (post["ts"], post["text"]) == (out["message_id"], "v2")


@pytest.mark.parametrize("case", ["missing", "other conversation", "other thread", "failing"])
def test_an_id_slack_does_not_give_is_null_and_the_file_is_sent_once(
    slack: tuple[FakeSlack, Start], monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    fake, start = slack
    real = fake.api
    info: dict[str, Any] = {
        "missing": {"ok": True, "file": {"id": "F1"}},
        "other conversation": {
            "ok": True,
            "file": {"shares": {"public": {"C2": [{"ts": "9.0", "thread_ts": "1.0"}]}}},
        },
        "other thread": {
            "ok": True,
            "file": {
                "shares": {"public": {"C1": [{"ts": "9.0"}, {"ts": "8", "thread_ts": "2.0"}]}}
            },
        },
        "failing": {"ok": False, "error": "missing_scope"},
    }[case]

    def api(method: str, a: dict[str, Any]) -> dict[str, Any]:
        if method == "files.info":
            return info
        return real(method, a)

    monkeypatch.setattr(fake, "api", api)
    # The wait ends after the third ask, not on a clock.
    scopes: list[anyio.CancelScope] = []
    naps: list[float] = []

    def move_on_after(delay: float) -> anyio.CancelScope:
        assert delay == slack_files.SHARE_WAIT_S
        scopes.append(anyio.CancelScope())
        return scopes[0]

    async def sleep(delay: float) -> None:
        naps.append(delay)
        if len(naps) == 3:
            scopes[0].cancel()
        await anyio.lowlevel.checkpoint()

    clock = SimpleNamespace(move_on_after=move_on_after, sleep=sleep, to_thread=anyio.to_thread)
    monkeypatch.setattr(slack_files, "anyio", clock)
    out = _call(start(), "upload_file", conversation="C1", path="a.txt", thread_id="1.0")
    assert out["message_id"] is None
    assert out["file_id"]
    # A refused lookup is not asked again.
    assert len(naps) == (0 if case == "failing" else 3)
    assert _uploads(fake) == 1


def test_the_id_is_the_post_in_the_conversation_and_thread_asked_for() -> None:
    file = {
        "shares": {
            "public": {
                "C1": [
                    {"ts": "30.000001"},
                    {"ts": "20.000001", "thread_ts": "10.000001"},
                    {"ts": "25.000001", "thread_ts": "25.000001"},
                ]
            },
            "private": {"D1": [{"ts": "7.000001"}]},
        }
    }
    assert slack_files.share_ts(file, "C1", "") == "25.000001"
    assert slack_files.share_ts(file, "C1", "10.000001") == "20.000001"
    assert slack_files.share_ts(file, "D1", "") == "7.000001"
    assert slack_files.share_ts(file, "C1", "11.000001") is None
    assert slack_files.share_ts({"shares": []}, "C1", "") is None


def test_a_reply_only_bot_may_edit_its_own_upload(
    slack: tuple[FakeSlack, Start], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, start = slack
    grants = slack_server.ReplyGrants({"momo": ["alice"]})
    monkeypatch.setattr(slack_server, "ReplyGrants", lambda allow: grants)
    mcp = start(SLACK_REPLY_ONLY="1")
    grants.conversations["momo"].add("C1")
    out = _call(mcp, "upload_file", conversation="C1", path="a.txt", comment="v1")
    _call(mcp, "update_message", conversation="C1", message_id=out["message_id"], text="v2")
    assert [m["text"] for m in fake.messages] == ["v2"]


def test_the_lookup_client_does_not_wait_out_a_rate_limit() -> None:
    client = slack_server.web_client("http://127.0.0.1:1", "x", rate_limit=False)
    assert [type(h).__name__ for h in client.retry_handlers] == ["ConnectionErrorRetryHandler"]


COMMENT = "**Done**, see [docs](https://d.example)\n\n| a | b |\n| - | - |\n| 1 | 2 |"
AS_TEXT = COMMENT.replace("[docs](https://d.example)", "<https://d.example|docs>")


@pytest.mark.parametrize("thread", ["", "1.0"])
def test_a_comment_renders_like_a_message(slack: tuple[FakeSlack, Start], thread: str) -> None:
    fake, start = slack
    out = _call(
        start(), "upload_file", conversation="C1", path="a.txt", thread_id=thread, comment=COMMENT
    )
    (post,) = fake.messages
    assert post.get("blocks") == [{"type": "markdown", "text": COMMENT}]
    assert (post["ts"], post["text"]) == (out["message_id"], AS_TEXT)
    assert (post["thread_ts"] or "") == thread and len(post["files"]) == 1
    assert _uploads(fake) == 1


@pytest.mark.parametrize("case", ["no id", "too long", "refused", "revoked", "slow"])
def test_a_comment_that_cannot_be_formatted_stays_readable_and_is_sent_once(
    slack: tuple[FakeSlack, Start], monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    fake, start = slack
    mcp = start()
    real = fake.api
    edits: list[str] = []

    def api(method: str, a: dict[str, Any]) -> dict[str, Any]:
        if method == "files.info" and case == "no id":
            return {"ok": False, "error": "missing_scope"}
        if method == "files.info" and case == "revoked":
            ctx = SimpleNamespace(headers={"authorization": "Bearer ev"})
            anyio.run(lambda: mcp._tool_manager.get_tool("set_posting").fn(ctx, allowed=False))
        if method == "chat.update":
            edits.append(a["ts"])
            return {"ok": False, "error": "invalid_blocks"}
        return real(method, a)

    monkeypatch.setattr(fake, "api", api)
    if case == "slow":
        monkeypatch.setattr(slack_server, "_COMMENT_EDIT_S", 0)
    tail = "y" * 12_000 if case == "too long" else ""
    out = _call(mcp, "upload_file", conversation="C1", path="a.txt", comment=COMMENT + tail)
    (post,) = fake.messages
    assert post["text"] == AS_TEXT + tail and not post.get("blocks")
    assert out["file_id"] and out["message_id"] == (None if case == "no id" else post["ts"])
    assert len(edits) == (1 if case == "refused" else 0)
    assert _uploads(fake) == 1


@pytest.mark.parametrize("stall", ["chat.update", "posture"])
def test_upload_returns_while_the_comment_edit_is_blocked(
    slack: tuple[FakeSlack, Start], monkeypatch: pytest.MonkeyPatch, stall: str
) -> None:
    fake, start = slack
    release, finished = Event(), Event()
    scope: anyio.CancelScope
    edits = []

    def edit_scope(delay: float) -> anyio.CancelScope:
        nonlocal scope
        assert delay == 10
        scope = anyio.CancelScope()
        return scope

    def block() -> None:
        # Fire the deadline from inside the actual worker, never before it starts.
        anyio.from_thread.run_sync(scope.cancel)
        try:
            assert release.wait(default_timeout()), "upload waited for the blocked worker"
        finally:
            finished.set()

    def conversation(conv: str) -> bool:
        if stall == "posture":
            block()
        return True

    def post(self: Any, method: str, body: dict[str, Any]) -> dict[str, Any]:
        assert method == "chat.update"
        edits.append(body["ts"])
        if stall == "chat.update":
            block()
        return {"ok": False, "error": "ratelimited", "retry_after": "0"}

    gate = SimpleNamespace(
        conversation=conversation,
        admit_account=lambda ids: True,
        exit_when_account_revoked=lambda: None,
    )
    monkeypatch.setattr(slack_server, "PostureGate", lambda _: gate)
    monkeypatch.setattr(slack_server, "REAL_BASE", fake.base + "/api/")
    mcp = start(CHANNEL_REAL="1", CHANNEL_TYPE="slack", SLACK_APP_TOKEN="xapp-fake")
    monkeypatch.setattr(slack_server.SlackApi, "_post", post)
    monkeypatch.setattr(
        slack_server,
        "anyio",
        SimpleNamespace(move_on_after=edit_scope, to_thread=anyio.to_thread, sleep=anyio.sleep),
    )
    try:
        out = _call(mcp, "upload_file", conversation="C1", path="a.txt", comment=COMMENT)
        assert not finished.is_set(), "upload waited for the blocked worker"
        assert out["message_id"] == fake.messages[0]["ts"]
    finally:
        release.set()
    assert finished.wait(default_timeout()), "edit worker did not finish"
    assert edits == ([out["message_id"]] if stall == "chat.update" else [])
    assert _uploads(fake) == 1

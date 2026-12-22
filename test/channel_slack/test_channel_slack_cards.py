"""Kiro Crew's own card tools on the Slack channel server: ``card_post``,
``card_update`` and ``card_notice``.

Only the gateway, holding a bot's events key, may call them; the model's key is
refused. A card is posted as the blocks Kiro Crew drew, in the thread it names,
and only while Kiro Crew lets the bot post. Each test runs the real server's tools
against the fake Slack on loopback (``scripts/channel_slack/fake_slack.py``).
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
from mcp.server.mcpserver.exceptions import ToolError

from kirocrew_channel_slack.server import create_server

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "channel_slack"))
from fake_slack import FakeSlack, serve  # noqa: E402

BLOCKS = [
    {"type": "section", "text": {"type": "plain_text", "text": "Make Sam a member?"}},
    {
        "type": "actions",
        "elements": [{"type": "button", "action_id": "kc_permission_save", "value": "card-1"}],
    },
]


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
    _call(mcp, "set_posting", "ev", allowed=True)
    try:
        yield fake, mcp
    finally:
        srv.shutdown()
        srv.server_close()


def _call(mcp: Any, tool: str, key: str = "ev", **args: Any) -> dict[str, Any]:
    ctx = SimpleNamespace(headers={"authorization": f"Bearer {key}"})
    fn = mcp._tool_manager.get_tool(tool).fn
    return anyio.run(lambda: fn(ctx, **args))  # type: ignore[no-any-return]


def test_a_card_is_posted_in_its_thread_and_redrawn(slack) -> None:
    fake, mcp = slack
    out = _call(
        mcp, "card_post", conversation="C1", thread_id="1.0", text="card", blocks=json.dumps(BLOCKS)
    )
    (card,) = [m for m in fake.messages if m["ts"] == out["message_id"]]
    assert card["thread_ts"] == "1.0" and card["blocks"] == BLOCKS and card["text"] == "card"
    done = BLOCKS[:1]
    _call(
        mcp,
        "card_update",
        conversation="C1",
        message_id=out["message_id"],
        text="Saved.",
        blocks=json.dumps(done),
    )
    assert card["blocks"] == done and card["text"] == "Saved."
    _call(mcp, "card_notice", conversation="C1", user="U0SAM", text="owner only", thread_id="1.0")
    assert fake.ephemeral[-1] == {"channel": "C1", "user": "U0SAM", "text": "owner only"}


@pytest.mark.parametrize("tool", ["card_post", "card_update", "card_notice"])
def test_the_models_key_cannot_call_a_card_tool(slack, tool: str) -> None:
    fake, mcp = slack
    args: dict[str, Any] = {"conversation": "C1", "text": "x"}
    if tool == "card_post":
        args.update(thread_id="", blocks="[]")
    elif tool == "card_update":
        args.update(message_id="1.0", blocks="[]")
    else:
        args.update(user="U0SAM")
    before = len(fake.messages)
    with pytest.raises(ToolError):
        _call(mcp, tool, "act", **args)
    assert len(fake.messages) == before and fake.ephemeral == []


_BLOCKS_REFUSED = {
    "an object": "{}",
    "not JSON": "not json",
    "too large": "[" + "1," * 30_000 + "1]",
}


@pytest.mark.parametrize("blocks", _BLOCKS_REFUSED.values(), ids=_BLOCKS_REFUSED.keys())
def test_blocks_that_are_not_a_bounded_list_are_refused(slack, blocks: str) -> None:
    fake, mcp = slack
    with pytest.raises(ToolError):
        _call(mcp, "card_post", conversation="C1", thread_id="", text="x", blocks=blocks)
    assert all(m["user"] != "UBOT" for m in fake.messages)


def test_no_card_is_posted_while_kiro_crew_holds_the_bots_posting(slack) -> None:
    fake, mcp = slack
    _call(mcp, "set_posting", "ev", allowed=False)
    with pytest.raises(ToolError):
        _call(mcp, "card_post", conversation="C1", thread_id="", text="x", blocks="[]")
    assert all(m["user"] != "UBOT" for m in fake.messages)


def test_the_model_cannot_edit_a_card(slack) -> None:
    fake, mcp = slack
    out = _call(
        mcp, "card_post", conversation="C1", thread_id="1.0", text="card", blocks=json.dumps(BLOCKS)
    )
    with pytest.raises(ToolError):
        _call(
            mcp, "update_message", "act", conversation="C1", message_id=out["message_id"], text="x"
        )
    (card,) = [m for m in fake.messages if m["ts"] == out["message_id"]]
    assert card["blocks"] == BLOCKS


def test_a_respawned_server_still_refuses_the_models_edit_of_a_card(tmp_path) -> None:
    fake = FakeSlack("xoxb-fake")
    srv = serve(fake)
    env = {
        "SLACK_API_BASE": fake.base + "/api/",
        "SLACK_BOT_TOKEN": "xoxb-fake",
        "CHANNEL_ACTION_KEYS": json.dumps({"act": "momo"}),
        "CHANNEL_EVENT_KEYS": json.dumps({"ev": "momo"}),
        "CHANNEL_STATE_DIR": str(tmp_path / "state"),
    }
    try:
        first = create_server(env)
        _call(first, "set_posting", "ev", allowed=True)
        out = _call(
            first,
            "card_post",
            conversation="C1",
            thread_id="1.0",
            text="c",
            blocks=json.dumps(BLOCKS),
        )
        again = create_server(env)
        with pytest.raises(ToolError):
            _call(
                again,
                "update_message",
                "act",
                conversation="C1",
                message_id=out["message_id"],
                text="x",
            )
    finally:
        srv.shutdown()
        srv.server_close()


def test_a_card_slack_refuses_is_not_posted_as_its_text(slack, monkeypatch) -> None:
    """A card without its buttons would wait for a press that cannot come: the
    refusal reaches Kiro Crew as a failed post instead."""
    fake, mcp = slack
    real_api = fake.api

    def refuse_blocks(method: str, a: dict[str, Any]) -> dict[str, Any]:
        if a.get("blocks"):
            return {"ok": False, "error": "invalid_blocks"}
        return real_api(method, a)  # type: ignore[no-any-return]

    monkeypatch.setattr(fake, "api", refuse_blocks)
    with pytest.raises(ToolError):
        _call(
            mcp,
            "card_post",
            conversation="C1",
            thread_id="1.0",
            text="c",
            blocks=json.dumps(BLOCKS),
        )
    assert all(m["user"] != "UBOT" for m in fake.messages)


def test_a_card_still_waiting_keeps_its_guard_past_the_kept_count(slack, monkeypatch) -> None:
    """Newer cards never push out the guard of one that can still be pressed."""
    import kirocrew_channel_slack.server as server

    fake, mcp = slack
    monkeypatch.setattr(server, "CARDS_KEPT", 2)
    first = _call(
        mcp, "card_post", conversation="C1", thread_id="1.0", text="c", blocks=json.dumps(BLOCKS)
    )
    for _ in range(4):
        _call(
            mcp,
            "card_post",
            conversation="C1",
            thread_id="1.0",
            text="c",
            blocks=json.dumps(BLOCKS),
        )
    with pytest.raises(ToolError):
        _call(
            mcp,
            "update_message",
            "act",
            conversation="C1",
            message_id=first["message_id"],
            text="x",
        )


def test_a_card_whose_guard_cannot_be_saved_is_withdrawn(tmp_path, monkeypatch) -> None:
    """A full state volume after Slack took the card: a respawn would forget its
    guard, so its buttons come off and the post fails; no card waits unguarded."""
    import kiro_crew.atomic_write as aw

    fake = FakeSlack("xoxb-fake")
    srv = serve(fake)
    env = {
        "SLACK_API_BASE": fake.base + "/api/",
        "SLACK_BOT_TOKEN": "xoxb-fake",
        "CHANNEL_ACTION_KEYS": json.dumps({"act": "momo"}),
        "CHANNEL_EVENT_KEYS": json.dumps({"ev": "momo"}),
        "CHANNEL_STATE_DIR": str(tmp_path / "state"),
    }

    def full(*a: Any, **k: Any) -> None:
        raise OSError("no space left on device")

    try:
        mcp = create_server(env)
        _call(mcp, "set_posting", "ev", allowed=True)
        monkeypatch.setattr(aw, "atomic_write", full)
        with pytest.raises(ToolError):
            _call(
                mcp,
                "card_post",
                conversation="C1",
                thread_id="1.0",
                text="c",
                blocks=json.dumps(BLOCKS),
            )
        (card,) = [m for m in fake.messages if m["text"] == "c"]
        assert not card.get("blocks")
    finally:
        srv.shutdown()
        srv.server_close()


def _env_with_state(fake: Any, state: Path) -> dict[str, str]:
    return {
        "SLACK_API_BASE": fake.base + "/api/",
        "SLACK_BOT_TOKEN": "xoxb-fake",
        "CHANNEL_ACTION_KEYS": json.dumps({"act": "momo"}),
        "CHANNEL_EVENT_KEYS": json.dumps({"ev": "momo"}),
        "CHANNEL_STATE_DIR": str(state),
    }


@pytest.mark.parametrize(
    "stored", ["{not json", json.dumps({"a": 1}), json.dumps([["C1"]])], ids=["bad", "dict", "row"]
)
def test_an_unreadable_card_registry_refuses_every_model_edit_and_new_card(
    tmp_path: Path, stored: str
) -> None:
    """Which posts are cards is not known after a respawn: no model edit runs, and
    no card is posted, so the registry it could not read is never written over."""
    fake = FakeSlack("xoxb-fake")
    srv = serve(fake)
    state = tmp_path / "state"
    state.mkdir()
    (state / "cards.json").write_text(stored, encoding="utf-8")
    try:
        mcp = create_server(_env_with_state(fake, state))
        _call(mcp, "set_posting", "ev", allowed=True)
        posted = _call(mcp, "send_message", "act", conversation="C1", text="plain")
        with pytest.raises(ToolError):
            _call(
                mcp,
                "update_message",
                "act",
                conversation="C1",
                message_id=posted["message_id"],
                text="x",
            )
        with pytest.raises(ToolError):
            _call(
                mcp,
                "card_post",
                conversation="C1",
                thread_id="1.0",
                text="c",
                blocks=json.dumps(BLOCKS),
            )
        assert (state / "cards.json").read_text(encoding="utf-8") == stored
    finally:
        srv.shutdown()
        srv.server_close()


def test_a_clean_registry_load_lets_edits_and_cards_through(tmp_path: Path) -> None:
    fake = FakeSlack("xoxb-fake")
    srv = serve(fake)
    state = tmp_path / "state"
    state.mkdir()
    (state / "cards.json").write_text("[]", encoding="utf-8")
    try:
        mcp = create_server(_env_with_state(fake, state))
        _call(mcp, "set_posting", "ev", allowed=True)
        posted = _call(mcp, "send_message", "act", conversation="C1", text="plain")
        _call(
            mcp,
            "update_message",
            "act",
            conversation="C1",
            message_id=posted["message_id"],
            text="x",
        )
        _call(
            mcp,
            "card_post",
            conversation="C1",
            thread_id="1.0",
            text="c",
            blocks=json.dumps(BLOCKS),
        )
    finally:
        srv.shutdown()
        srv.server_close()

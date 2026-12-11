"""A native Slack turn's answer edited into its message shows its table as a table.

With ``messaging.use_transport`` off, an answer the stream did not carry is put into
its message with ``chat.update``: the placeholder of a stream that never started, a
stream demoted at the seal, or the overwrite that drops a refused model's text or a
redacted copy. mrkdwn has no table, so ``_final_update_landed``
(``handler_runtime/stream.py``) edits a reply ``markdown_table_parts`` gives parts for
in as ``markdown`` blocks, which Slack draws. A reply a redaction pass changed, one
the reply decorator changed and an edit Slack refuses keep the text, where a table is
bullets.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from slack_handler_composition_contract_helpers import (  # noqa: F401 -- fixture by name
    _complete,
    _Slack,
    _text,
    _turn,
    world_fixture,
)

from kiro_crew.acp.engine_fallback import ModelFallbackNotice
from kiro_crew.acp.types import EVENT_MODEL_FALLBACK, AcpEvent
from kiro_crew.slack import handler
from kiro_crew.testing.synthetic_credentials import github_classic

_TABLE = "| Region | Zone |\n|---|---|\n| eu-west-1 | a |"
_TABLE_REPLY = f"Here is the list.\n\n{_TABLE}\n\nThat is all."
_TABLE_AS_BULLETS = "*Region | Zone*\n• *eu-west-1:* a"
_AS_BLOCKS = [{"type": "markdown", "text": _TABLE_REPLY}]


@pytest.fixture
def native(world):
    """The native turn's harness, with an edit that takes ``blocks`` as Slack's does."""

    async def _update(self, channel, ts, text="", blocks=None):
        self._maybe_fail("update_message")
        self.actions.append(
            ("update", {"channel": channel, "ts": ts, "text": text, "blocks": blocks})
        )

    world.monkeypatch.setattr(_Slack, "update_message", _update)
    return world


def _last_edit(slack: _Slack) -> dict:
    return [payload for kind, payload in slack.actions if kind == "update"][-1]


def _failure_notices(slack: _Slack) -> list[dict]:
    return [p for k, p in slack.actions if k == "post" and "went wrong" in p["text"]]


@pytest.mark.asyncio
async def test_an_answer_edited_into_its_placeholder_draws_its_table(native):
    slack, _ = await _turn(native, [_text(_TABLE_REPLY), _complete()], stream=False)

    assert _last_edit(slack)["blocks"] == _AS_BLOCKS, slack.actions


@pytest.mark.asyncio
async def test_a_stream_demoted_at_the_seal_draws_the_table_in_its_edit(native):
    # The last append and its retry are refused and the rotation fails, so the
    # stream demotes inside the seal and the edit delivers the whole answer.
    events = [_text("Here is the list.\n\n"), _text(f"{_TABLE}\n\nThat is all."), _complete()]
    slack, _ = await _turn(
        native, events, fail=(("append_stream", 2), ("append_stream", 3), ("start_stream", 2))
    )

    assert _last_edit(slack)["blocks"] == _AS_BLOCKS, slack.actions


@pytest.mark.asyncio
async def test_an_overwrite_of_a_refused_models_text_draws_the_table(native):
    # The refused model's streamed words are dropped and the message is rewritten
    # with the fallback model's answer, which no redaction pass changed.
    hop = AcpEvent(
        kind=EVENT_MODEL_FALLBACK,
        model_fallback=ModelFallbackNotice("model-a", "model-b", "refused"),
    )
    events = [_text("I can't help with that."), hop, _text(_TABLE_REPLY), _complete()]
    slack, _ = await _turn(native, events)

    # Any fallback notice the delivery prepends rides in the same block.
    blocks = _last_edit(slack)["blocks"] or []
    assert [b["type"] for b in blocks] == ["markdown"], slack.actions
    assert blocks[0]["text"].endswith(_TABLE_REPLY), slack.actions
    assert "help with that" not in blocks[0]["text"], slack.actions


@pytest.mark.asyncio
async def test_a_redaction_overwrite_keeps_the_table_as_bullets(native):
    # A raw table has no column name beside a value; the bullets do.
    reply = f"key {github_classic(seed=145)}\n\n{_TABLE}"
    slack, _ = await _turn(native, [_text(reply), _complete()])

    edit = _last_edit(slack)
    assert edit["blocks"] is None and _TABLE_AS_BULLETS in edit["text"], slack.actions
    assert "[REDACTED" in edit["text"], slack.actions


@pytest.mark.asyncio
async def test_a_refused_table_edit_puts_the_answer_in_as_text(native):
    recording = _Slack.update_message

    async def _refusing(self, channel, ts, text="", blocks=None):
        await recording(self, channel, ts, text, blocks)
        if blocks:
            raise RuntimeError("invalid_blocks")

    native.monkeypatch.setattr(_Slack, "update_message", _refusing)
    slack, _ = await _turn(native, [_text(_TABLE_REPLY), _complete()], stream=False)

    edits = [payload for kind, payload in slack.actions if kind == "update"]
    assert [e["blocks"] for e in edits[-2:]] == [_AS_BLOCKS, None], slack.actions
    assert _TABLE_AS_BULLETS in edits[-1]["text"], slack.actions
    assert _failure_notices(slack) == [], slack.actions


@pytest.mark.asyncio
async def test_a_decorated_answer_keeps_its_text(native):
    def _decorate(text, **_):
        return f"{text}\n\n_Expires soon._"

    context = SimpleNamespace(dashboard=SimpleNamespace(decorate_reply=_decorate))
    native.monkeypatch.setattr(handler, "current_context", lambda: context)
    slack, _ = await _turn(native, [_text(_TABLE_REPLY), _complete()], stream=False)

    edit = _last_edit(slack)
    assert edit["blocks"] is None and edit["text"].endswith("_Expires soon._"), slack.actions
    assert _TABLE_AS_BULLETS in edit["text"], slack.actions

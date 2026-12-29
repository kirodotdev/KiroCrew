"""``goal_read`` on a full goal record reaches the Bot whole.

Every kirocrew-mate tool answer leaves the server through ``build_tool_response``,
which keeps the first ``MAX_RESPONSE_LEN`` characters. The record is held to
``member_goals._RECORD_MAX_BYTES``; the tool's answer must stay under the cut for
any record that cap admits, or the Bot receives torn JSON.
"""

from __future__ import annotations

import json
from typing import Any

from guide_route_helpers import FakeState
from member_goals_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    READ,
    _call,
    _owner_ok,
    _quiet_sel,
    _seed,
    _slug,
    _thread,
)

from kiro_crew import mcp_mate, member_goals
from kiro_crew.agent_files import ASSISTANT_MEMBER_NAME
from kiro_crew.validation import MAX_RESPONSE_LEN, build_tool_response

NOW = 1_790_000_000.123456
#: Enough key results that MAX_READINGS short readings on each overflow the record
#: cap, so the write keeps the most readings the cap admits.
_READING_BYTES = len(json.dumps({"value": str(member_goals.MAX_READINGS), "at": NOW}))
KEY_RESULTS = member_goals._RECORD_MAX_BYTES // (member_goals.MAX_READINGS * _READING_BYTES) + 1


def test_goal_read_on_a_full_record_is_whole_json_with_every_reading(_floor_monkeypatch) -> None:
    _floor_monkeypatch.setattr(member_goals, "_now", lambda: NOW)
    _seed()
    state = FakeState()
    slot = _thread(state, ASSISTANT_MEMBER_NAME, user_sent=False)
    slug = _slug(ASSISTANT_MEMBER_NAME)
    member_goals.set_goal(slug, ASSISTANT_MEMBER_NAME, "Ship", by="user")
    member_goals.set_key_results(
        slug,
        ASSISTANT_MEMBER_NAME,
        [{"text": f"Key result {n}", "target": "40"} for n in range(KEY_RESULTS)],
    )

    def full(rec: dict[str, Any]) -> None:
        # Short readings, as a number often is, fit the most readings under the
        # cap; the write drops the oldest until the record fits.
        for kr in rec["key_results"]:
            kr["readings"] = [
                {"value": str(n), "at": NOW - member_goals.MAX_READINGS + n}
                for n in range(member_goals.MAX_READINGS)
            ]

    member_goals._mutate(slug, ASSISTANT_MEMBER_NAME, full)
    raw = member_goals.member_goals_path(slug).read_bytes()
    assert len(raw) > member_goals._RECORD_MAX_BYTES - 1024, "the record is full"

    status, view = _call(state, READ, {}, slot.key)
    assert status == 200, view
    _floor_monkeypatch.setattr(mcp_mate, "_post", lambda *_a, **_k: view)
    text = mcp_mate._goal_call("goal_read", {}, "sk")
    sent = build_tool_response(text)["content"][0]["text"]

    assert len(text) <= MAX_RESPONSE_LEN, (
        f"goal_read on a full record is {len(text):,} chars; "
        f"the {MAX_RESPONSE_LEN:,}-char tool cut tears its JSON"
    )
    assert sent == text
    assert json.loads(sent) == view

"""``GET /v1/crew/events``: one conversation's event stream and the instance stream, as paged JSON."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, APP_WITH_BOTS, OWNER, Case


def _is_one_turn_from_start_to_end(body: Any) -> None:
    kinds = [event["type"] for event in body["events"]]
    assert (kinds[0], kinds[-1]) == ("turn.started", "turn.completed"), body
    assert set(kinds[1:-1]) == {"message.created"}, body
    assert [event["seq"] for event in body["events"]] == list(range(1, len(kinds) + 1)), body
    assert (body["latest_seq"], body["has_more"]) == (len(kinds), False), body
    assert body["events"][-1]["data"] == {"result": "completed"}, body
    assert "hello" not in str(body), body


def _is_only_the_newest_number(body: Any) -> None:
    assert body["events"] == [] and body["latest_seq"] >= 2, body


def _names_where_to_resync(body: Any) -> None:
    error = body["error"]
    assert error["type"] == "resync_required_error", body
    assert error["latest_seq"] >= error["oldest_seq"] >= 1, body


def _is_the_instance_stream(body: Any) -> None:
    # The query's own turn made at least one conversation.
    assert body["latest_seq"] >= 1 and body["has_more"] is False, body
    for event in body["events"]:
        assert event["type"] in (
            "conversation.created",
            "conversation.deleted",
            "grant.revoked",
            "chat.created",
            "chat.updated",
            "chat.closed",
            "chat.turn.started",
            "chat.turn.completed",
        )
        assert event["response"] is None, body


def _is_an_empty_stream(body: Any) -> None:
    assert (body["events"], body["latest_seq"], body["has_more"]) == ([], 0, False), body


def _holds_only_background_turn_ends(body: Any) -> None:
    assert body["has_more"] is False, body
    for event in body["events"]:
        assert event["type"].startswith("response."), body


def _of_a_turn(**query: str) -> Any:
    return lambda gateway: {"conversation": gateway.conversation_with_a_turn(), **query}


CASES = [
    Case(
        "the owner reads a conversation's events from the start",
        OWNER,
        200,
        query=_of_a_turn(since="0"),
        check=_is_one_turn_from_start_to_end,
    ),
    Case(
        "limit 0 answers the newest seq alone",
        OWNER,
        200,
        query=_of_a_turn(since="0", limit="0"),
        check=_is_only_the_newest_number,
    ),
    Case(
        "a cursor past the newest event must resync",
        OWNER,
        410,
        "resync_required",
        query=_of_a_turn(since="100000"),
        check=_names_where_to_resync,
    ),
    Case(
        "a conversation nobody made has no stream",
        OWNER,
        404,
        "not_found",
        query={"conversation": "conv_" + "0" * 32, "since": "0"},
    ),
    Case(
        "the owner reads the instance stream",
        OWNER,
        200,
        # A turn that starts its own conversation writes conversation.created.
        query=lambda gateway: (
            {"since": "0", "limit": "1000"} if gateway.conversation_with_a_turn() else {}
        ),
        check=_is_the_instance_stream,
    ),
    Case(
        "an app reads the stream of a conversation its grant opened",
        APP,
        200,
        query=lambda gateway: {"conversation": gateway.app_conversation(), "since": "0"},
        check=_is_an_empty_stream,
    ),
    Case(
        "the owner's conversation has no stream for an app",
        APP,
        404,
        "not_found",
        query=_of_a_turn(since="0", wait="30"),
    ),
    Case(
        # conversations:read names the ends of the grant's own background turns.
        "an app with conversations:read reads its instance stream",
        APP,
        200,
        query={"since": "0"},
        check=_holds_only_background_turn_ends,
    ),
    Case(
        "an app without conversations:read is refused",
        APP_WITH_BOTS,
        403,
        "insufficient_scope",
        query={"conversation": "conv_" + "0" * 32, "since": "0", "wait": "30"},
    ),
]

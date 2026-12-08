"""``GET /v1/crew/artifacts/{artifact_id}/comments``: a reply reads its thread's status.

Threads are one level deep and a reply inherits its root's status
(``artifact_store.comments.filter_comments_for_forward``, docs/system-specs/modules/
artifacts.md "Forwarding filter"). The dashboard's resolve, review and reopen routes
change the root alone (``store.update_comment(slug, root_id, status=...)``), so the
status a reply was stored with is the thread's status at the moment it was written.
The list must serve each reply the status of its thread, as the POST answers a new
reply with its root's status, or an app keeps reading a resolved thread's replies as
open feedback.
"""

from __future__ import annotations

import pytest
import test_crew_api_app_credential as kit
import test_crew_api_artifact_comments as base
import test_crew_api_artifacts as f1

audit, clock, store, library = kit.audit, kit.clock, kit.store, f1.library
BOTH = f1.BOTH


async def _thread_with_replies(library, store, tokens, replies: int) -> str:
    made = await base._made_by(store, tokens)
    base._note(library, made, "root", author="me", body="please fix the totals")
    for n in range(replies):
        status, _ = await base._post(
            base._app_post(made, store, tokens, {"text": f"answer {n}", "parent_id": "root"})
        )
        assert status == 201
    return made


def _statuses(body) -> dict[str, int]:
    seen: dict[str, int] = {}
    for row in body["data"]:
        seen[row["status"]] = seen.get(row["status"], 0) + 1
    return seen


@pytest.mark.asyncio
@pytest.mark.parametrize("replies", [1, 5, 20])
async def test_replies_of_a_resolved_thread_read_resolved(library, store, clock, replies) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _thread_with_replies(library, store, tokens, replies)
    # What POST /api/artifacts/{slug}/comments/{id}/resolve does: the root alone.
    library.store.update_comment(made, "root", status="resolved")
    for request in (
        base._app_get(made, store, tokens, "limit=100"),
        base._request("GET", base._path(made, "limit=100")),
    ):
        status, body = await base._get(request)
        assert status == 200
        # Count the rows that still read as open feedback in a resolved thread.
        assert _statuses(body).get("open", 0) == 0, _statuses(body)
        assert _statuses(body) == {"resolved": replies + 1}
    # A page that holds replies but not their root still serves the root's status.
    status, body = await base._get(base._app_get(made, store, tokens, "limit=1&after=root"))
    assert (status, _statuses(body)) == (200, {"resolved": 1})


@pytest.mark.asyncio
async def test_a_reply_written_while_resolved_reads_open_once_the_thread_is_reopened(
    library, store, clock
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await base._made_by(store, tokens)
    base._note(library, made, "root", author="me", body="the user's note", status="resolved")
    status, posted = await base._post(
        base._app_post(made, store, tokens, {"text": "late answer", "parent_id": "root"})
    )
    assert (status, posted["status"]) == (201, "resolved")
    library.store.update_comment(made, "root", status="open")  # the reopen route
    status, body = await base._get(base._app_get(made, store, tokens))
    assert status == 200
    assert {row["id"]: row["status"] for row in body["data"]} == {
        "root": "open",
        posted["id"]: "open",
    }


@pytest.mark.asyncio
async def test_a_thread_in_review_reads_review_on_every_reply(library, store, clock) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    replies = 3
    made = await _thread_with_replies(library, store, tokens, replies)
    library.store.update_comment(made, "root", status="review")  # the mark-review route
    status, body = await base._get(base._app_get(made, store, tokens))
    assert (status, _statuses(body)) == (200, {"review": replies + 1})


@pytest.mark.asyncio
async def test_a_root_and_its_own_status_are_unchanged(library, store, clock) -> None:
    """Control: roots of separate threads keep their own statuses."""
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await base._made_by(store, tokens)
    base._note(library, made, "r1", author="me", body="a", status="resolved")
    base._note(library, made, "r2", author="me", body="b")
    status, body = await base._get(base._app_get(made, store, tokens))
    assert {row["id"]: row["status"] for row in body["data"]} == {"r1": "resolved", "r2": "open"}

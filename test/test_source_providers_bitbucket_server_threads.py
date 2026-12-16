"""Bitbucket Server review threads: every nested reply reaches the panel, in order.

Bitbucket Server nests each reply in the ``comments`` list of the comment it
answers, so a back-and-forth grows one level per message. The provider's comment
walk keeps every reply in the order a recursive walk takes, up to its row cap,
which marks "review discussions" partial. The stubbed instance and its fixtures
come from ``test_source_providers_bitbucket_server``.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_source_providers_bitbucket_server import (  # noqa: F401  (fixtures, by name)
    PR_API,
    PR_URL,
    _cold_allowlists,
    _Instance,
    _isolated_caches,
    _ms,
    _routes,
    config_file,
    listed,
    vault,
)

from kiro_crew.dashboard.source_providers import bitbucket_server, links


def _reply_chain(messages: int, first_id: int = 500) -> dict[str, Any]:
    """A comment whose replies each answer the one before, as Bitbucket nests them."""
    node: dict[str, Any] = {}
    for index in reversed(range(messages)):
        node = {
            "id": first_id + index,
            "text": f"message {index}",
            "author": {"displayName": "Reviewer One" if index % 2 == 0 else "Dev One"},
            "createdDate": _ms(1 + index),
            "comments": [node] if node else [],
        }
    return node


async def _thread_rows(monkeypatch, comment: dict[str, Any]) -> tuple[list[dict], list[str]]:
    activity = {
        "id": 990,
        "action": "COMMENTED",
        "createdDate": _ms(1),
        "comment": comment,
        "commentAnchor": {"path": "src/cache.py", "line": 1},
    }
    routes = _routes()
    routes[f"{PR_API}/activities?limit=100"] = (200, {"isLastPage": True, "values": [activity]})
    monkeypatch.setattr(bitbucket_server, "ClientSession", _Instance(routes).session)
    payload = await bitbucket_server.PROVIDER.fetch_full(links.parse_source_url(PR_URL))
    return payload["comments"], payload["partialSections"]


@pytest.mark.asyncio
@pytest.mark.parametrize("levels", [8, 9, 11, 40])
async def test_a_deep_reply_thread_keeps_every_reply_in_order(
    config_file, listed, vault, monkeypatch, levels  # noqa: F811
) -> None:
    rows, partial = await _thread_rows(monkeypatch, _reply_chain(levels + 1))
    assert [row["body"] for row in rows] == [f"message {index}" for index in range(levels + 1)]
    assert {(row["threadId"], row["path"], row["line"]) for row in rows} == {
        ("500", "src/cache.py", 1)
    }
    assert partial == []


@pytest.mark.asyncio
async def test_a_reply_chain_past_the_row_cap_marks_discussions_partial(
    config_file, listed, vault, monkeypatch  # noqa: F811
) -> None:
    cap = bitbucket_server._MAX_COMMENTS
    rows, partial = await _thread_rows(monkeypatch, _reply_chain(cap + 100))
    assert [row["body"] for row in rows] == [f"message {index}" for index in range(cap)]
    assert partial == ["review discussions"]


@pytest.mark.asyncio
async def test_a_wide_thread_keeps_reply_order_and_skips_a_reply_slot_with_no_comment(
    config_file, listed, vault, monkeypatch  # noqa: F811
) -> None:
    # Forty direct replies; the second is answered once, then by a deep chain,
    # and one of its reply slots holds no comment object.
    shallow = [{"id": 2 + index, "text": f"reply {index}"} for index in range(40)]
    shallow[1]["comments"] = [{"id": 99, "text": "answer"}, None, _reply_chain(10, first_id=600)]
    rows, partial = await _thread_rows(monkeypatch, {"id": 1, "text": "root", "comments": shallow})
    chain = [f"message {index}" for index in range(10)]
    rest = [f"reply {index}" for index in range(2, 40)]
    expected = ["root", "reply 0", "reply 1", "answer", *chain, *rest]
    assert [row["body"] for row in rows] == expected
    assert partial == []

"""A link written straight before a fullwidth mark or a no-break space gets its chip.

CJK prose puts a mark such as 。 or （ right after a URL, with no space between.
The token step that the session card and the unlink check share must end the
URL at that mark, as the website's own link scan does; otherwise the URL and
the text after it form one candidate that the parser refuses.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web

from kiro_crew.dashboard.chat_handlers import api_chat_slot_source_links
from kiro_crew.dashboard.handlers.source_providers import parse_source_url
from kiro_crew.dashboard.source_providers.contract import source_ref_identity_key
from kiro_crew.dashboard.state import _ChatSlot

PR = "https://github.com/acme/widgets/pull/57"
ISSUE = "https://github.com/acme/widgets/issues/58"
JIRA = "https://acme.atlassian.net/browse/OPS-12"
LINKS = (PR, ISSUE, JIRA)

MARKS = {
    "ideographic-full-stop": "。",
    "ideographic-comma": "、",
    "fullwidth-comma": "，",
    "fullwidth-paren": "（",
    "fullwidth-colon": "：",
    "corner-bracket": "」",
    "nbsp": "\u00a0",
}


def _slot(reply: str) -> _ChatSlot:
    slot = _ChatSlot("s1")
    slot.append("assistant", reply, ts="t1")
    return slot


def _reply(mark: str) -> str:
    """Each link followed by *mark* and then CJK text, one link per line."""
    return "".join(f"见 {url}{mark}已合并\n" for url in LINKS)


async def _expanded(slot: _ChatSlot) -> dict:
    """The body of the real ``GET`` source-links route behind the "+N" chip."""
    request = MagicMock(spec=web.Request)
    request.method = "GET"
    request.match_info = {"slot": "s1"}
    request.get = lambda key, default=None: "" if key == "app" else default
    state = MagicMock()
    state._slots = {"s1": slot}
    request.app = {"state": state}
    with (
        patch("kiro_crew.dashboard.source_providers.chip_refresh.schedule_expanded_check_refresh"),
        patch(
            "kiro_crew.dashboard.handlers.source_providers.ensure_gitlab_hosts_loaded",
            return_value=None,
        ),
        patch(
            "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
            return_value=False,
        ),
        patch("kiro_crew.dashboard.chat_handlers.sel"),
    ):
        resp = await api_chat_slot_source_links(request)
    assert resp.status == 200
    return json.loads(resp.text)


def _identity_key(url: str) -> str:
    return source_ref_identity_key(parse_source_url(url).identity)


@pytest.mark.asyncio
@pytest.mark.parametrize("mark", list(MARKS.values()), ids=list(MARKS))
async def test_each_link_against_a_fullwidth_mark_gets_its_chip(mark):
    slot = _slot(_reply(mark))

    card = slot.to_dict()
    assert card["source_links_total"] == 3
    assert {link["url"] for link in card["source_links"]} == set(LINKS)

    body = await _expanded(slot)
    assert body["total"] == 3
    assert {link["url"] for link in body["links"]} == set(LINKS)


def test_the_unlink_check_sees_the_same_mention():
    for mark in MARKS.values():
        slot = _slot(_reply(mark))
        assert all(slot.mentions_source_identity(_identity_key(url)) for url in LINKS), mark
        # The mark ends the token; it never turns the link into another one.
        assert not slot.mentions_source_identity(_identity_key(PR + "0"))


def test_a_link_cut_before_an_ellipsis_names_no_other_target():
    # A row shortened with ``text[:n] + "…"``, cut inside the number of pull/43162.
    cut = "https://github.com/acme/widgets/pull/43"
    slot = _ChatSlot("s1")
    slot.append("card", f"Pinned: always rebase before you push to {cut}…", ts="t1")

    assert slot.to_dict()["source_links_total"] == 0
    assert not slot.mentions_source_identity(_identity_key(cut))


def test_ascii_shapes_keep_their_chips():
    reply = (
        "(see https://github.com/acme/widgets/pull/57) and "
        "[the issue](https://github.com/acme/widgets/issues/58), then "
        "https://acme.atlassian.net/browse/OPS-12?focusedCommentId=1 and "
        "https://github.com/acme/widgets/pull/59/\n"
    )
    slot = _slot(reply)
    links = slot.source_links_payload()["links"]
    assert {link["url"] for link in links} == {*LINKS, "https://github.com/acme/widgets/pull/59"}

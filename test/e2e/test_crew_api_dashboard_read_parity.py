"""The Crew API chat list against the dashboard's own chat list, on one real gateway.

The dashboard reads its chats through ``/api/chat/slots``; an app reads them through
``GET /v1/crew/chats``. This module matches the two lists row by row. It computes each
dashboard row's chat id itself, from the gateway's own ``token_signing.key`` and the
row's ``history_key``, through ``crew_api_chat_rows.id_key`` and ``chat_id``, the
functions the Public list uses. Then:

* the same chats: the Public ids are exactly the ids of the dashboard rows the
  Public list should list, and an incognito or temporary chat, which is on the
  dashboard, is in neither set;
* the same facts: each Public row equals this module's own projection of its
  dashboard row (title redacted and cut to 80, the status flags, the turn times, the
  last speaker, the parent, the conductor mark). The projection is written here, not
  imported from ``crew_api_chat_rows``, so a change on one side alone fails.

:data:`KNOWN_DIFFERENCES` names what the dashboard reads that the Crew API does not
serve. Each row is a check that passes once the Crew API covers it, run as a strict
xfail: when one passes, the run fails and the row is deleted.

Gated like the other real-gateway modules (``docs/ci/e2e-gate.md``): ``KIROCREW_E2E``
lifts the skip, and the cases run with ``-n0``.
"""

from __future__ import annotations

import json
import os
import urllib.parse
from collections.abc import Callable, Iterator
from datetime import datetime
from typing import Any

import pytest
from e2e.crew_api_contract_gateway import Gateway
from e2e.test_gateway_boot_matrix import _await_assistant_reply, _booted

from kiro_crew.dashboard import crew_api_chat_rows
from kiro_crew.dashboard.state import NEW_SESSION_TITLE
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.testing.fake_acp_backend import TOOL_TRIGGER
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

pytestmark = pytest.mark.skipif(
    not os.environ.get("KIROCREW_E2E"),
    reason="Boots a real gateway. Set KIROCREW_E2E=1 to run.",
)

DASHBOARD_LIST = "/api/chat/slots?crew=all"
PUBLIC_LIST = "/v1/crew/chats"


@pytest.fixture(scope="module")
def seeded() -> Iterator[tuple[Gateway, dict[str, str]]]:
    """One gateway and the keys of the chats this module made, by what each is."""
    with _booted("minimal") as (handle, client):
        talked = str(client.post("/api/chat/slots", {})["key"])
        # The turn makes a tool call (D1); a chat's items answer 409 while a turn holds it.
        client.post("/api/chat?ws=1", {"message": f"hello {TOOL_TRIGGER}", "slot": talked})
        _await_assistant_reply(client, talked)
        wait_until(
            lambda: not client.get(f"/api/chat/slots/{talked}")["running"],
            timeout=FALLBACK_TIMEOUT_SECS,
            interval=0.5,
        )
        chats = {
            "talked": talked,
            "empty": str(client.post("/api/chat/slots", {})["key"]),
            "incognito": str(client.post("/api/chat/slots", {"memory_mode": "incognito"})["key"]),
            "temporary": str(client.post("/api/chat/slots", {"memory_mode": "temporary"})["key"]),
        }
        yield Gateway(handle), chats


def _chat_ids(gateway: Gateway, rows: list[dict[str, Any]]) -> dict[str, str]:
    """Each dashboard row's chat id by its ``key``, made under the gateway's own key."""
    secret = (gateway.home / "token_signing.key").read_bytes()
    key = crew_api_chat_rows.id_key(secret)
    return {
        row["key"]: crew_api_chat_rows.chat_id(key, row["history_key"])
        for row in rows
        if isinstance(row.get("history_key"), str) and row["history_key"]
    }


def _rows(reply: Any) -> list[dict[str, Any]]:
    assert reply.status == 200, reply.status
    body = json.loads(reply.body)
    return list(body["data"] if isinstance(body, dict) and "data" in body else body)


def _dashboard_rows(gateway: Gateway) -> list[dict[str, Any]]:
    reply = gateway.owner_as_dashboard("GET", DASHBOARD_LIST)
    assert reply.status == 200, reply.status
    body = json.loads(reply.body)
    return list(body["slots"] if isinstance(body, dict) else body)


def _both(gateway: Gateway) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The dashboard's list and the Public list, read while the chats held still.

    The gateway keeps working on a chat after its turn (it names it, for one), so the
    Public list is read between two dashboard reads, and the pair is kept only when
    those two agree.
    """
    pair: list[list[dict[str, Any]]] = []

    def still() -> bool:
        first = _dashboard_rows(gateway)
        public = _rows(gateway.owner_call("GET", PUBLIC_LIST))
        again = _dashboard_rows(gateway)
        pair[:] = [first, public]
        return first == again

    wait_until(
        still,
        timeout=FALLBACK_TIMEOUT_SECS,
        interval=0.5,
        describe=lambda: f"the dashboard's list kept changing\n{gateway.diagnostics()}",
    )
    return pair[0], pair[1]


def _seconds(value: object) -> int | None:
    if not isinstance(value, str) or not value:
        return None
    moment = datetime.fromisoformat(value)
    return int((moment if moment.tzinfo else moment.astimezone()).timestamp())


def _title(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip() or value == NEW_SESSION_TITLE:
        return None
    value, _ = redact_exfiltration_urls(value)
    value, _ = redact_credentials(value)
    return value[:80] or None


def _status(row: dict[str, Any]) -> str:
    for status, flag in (
        ("needs_approval", "pending_approval"),
        ("needs_input", "needs_input"),
        ("needs_choice", "has_options"),
        ("running", "running"),
    ):
        if row.get(flag) is True:
            return status
    return "idle"


def _expected(row: dict[str, Any], ids: dict[str, str]) -> dict[str, Any]:
    """What the Public list should say about the chat of dashboard *row*."""
    parent = row.get("parent")
    parent_key = (
        parent.get("key")
        if isinstance(parent, dict) and parent.get("ancestor") is not True
        else None
    )
    return {
        "title": _title(row.get("title")),
        "parent_id": ids.get(parent_key) if isinstance(parent_key, str) else None,
        "conductor": row.get("crew_mode_root") is True,
        "status": _status(row),
        "last_turn_at": _seconds(row.get("last_turn_ts")),
        "last_activity_at": _seconds(row.get("last_activity_ts")),
        "last_speaker": {"user": "user", "assistant": "agent"}.get(row.get("last_conv_role") or ""),
    }


def test_the_two_lists_hold_the_same_chats(seeded: tuple[Gateway, dict[str, str]]) -> None:
    gateway, chats = seeded
    dashboard, public = _both(gateway)
    ids = _chat_ids(gateway, dashboard)
    assert set(chats.values()) <= set(ids), "a chat this module made is not on the dashboard"
    listed = {row["id"] for row in public}

    assert listed <= set(ids.values()), "the Public list holds a chat the dashboard does not"
    assert {ids[chats["talked"]], ids[chats["empty"]]} <= listed
    assert ids[chats["incognito"]] not in listed
    assert ids[chats["temporary"]] not in listed


def test_each_public_row_says_what_its_dashboard_row_says(
    seeded: tuple[Gateway, dict[str, str]],
) -> None:
    gateway, chats = seeded
    dashboard, public = _both(gateway)
    ids = _chat_ids(gateway, dashboard)
    served_ids = {row["id"] for row in public}
    # A parent is named only when the Public list lists it too.
    listed = {key: chat for key, chat in ids.items() if chat in served_ids}
    by_id = {ids[row["key"]]: row for row in dashboard if row["key"] in ids}
    assert public, "no listed chat to compare"
    for served in public:
        expected = _expected(by_id[served["id"]], listed)
        assert {name: served[name] for name in expected} == expected, served["id"]
    talked = next(row for row in public if row["id"] == ids[chats["talked"]])
    assert talked["last_speaker"] == "agent"
    assert talked["last_turn_at"] is not None


def test_the_slot_detail_names_the_chat_id_the_public_list_lists(
    seeded: tuple[Gateway, dict[str, str]],
) -> None:
    gateway, chats = seeded
    dashboard, public = _both(gateway)
    ids = _chat_ids(gateway, dashboard)
    listed = {row["id"] for row in public}
    for name, key in chats.items():
        plain = gateway.owner_as_dashboard("GET", f"/api/chat/slots/{key}")
        assert plain.status == 200, (name, plain.status)
        assert "crew_chat_id" not in json.loads(plain.body), name
        asked = gateway.owner_as_dashboard("GET", f"/api/chat/slots/{key}?crew_chat_id=1")
        assert asked.status == 200, (name, asked.status)
        expected = ids[key] if ids[key] in listed else None
        assert json.loads(asked.body)["crew_chat_id"] == expected, name
    assert {name for name, key in chats.items() if ids[key] in listed} == {"talked", "empty"}


def test_the_items_list_the_tool_call_the_dashboard_draws(
    seeded: tuple[Gateway, dict[str, str]],
) -> None:
    # ``seeded``'s turn made a tool call, which the dashboard draws from its /api/* reads.
    gateway, chats = seeded
    chat_id = _chat_ids(gateway, _dashboard_rows(gateway))[chats["talked"]]
    items = _rows(gateway.owner_call("GET", f"{PUBLIC_LIST}/{chat_id}/items"))
    assert any(item["type"] == "mcp_call" for item in items), items


def _writes(gateway: Gateway, _chat_id: str) -> None:
    assert gateway.owner_call("POST", PUBLIC_LIST, {}).status in (200, 201)


#: What the dashboard reads that the Crew API does not serve, with the reason. Strict
#: xfail. The id is final-A's D4.
KNOWN_DIFFERENCES: dict[str, tuple[str, Callable[[Gateway, str], None]]] = {
    "D4 every write stays on /api/*": (
        "The chat list is a read; creating, sending and changing a chat stay on "
        "/api/chat/slots/*.",
        _writes,
    ),
}


# ── an artifact's versions: the Owner route against its /api twin ────────────


def _dashboard_post(gateway: Gateway, target: str, payload: Any) -> Any:
    """A write as the owner's dashboard page makes it, through the session cookie."""
    reply = gateway.owner_as_dashboard("POST", target, payload)
    assert reply.status in (200, 201), (target, reply.status)
    return json.loads(reply.body)


@pytest.fixture(scope="module")
def library(seeded: tuple[Gateway, dict[str, str]]) -> dict[str, str]:
    """Artifacts the dashboard made on the same gateway, by kind: a markdown one with
    three versions and a canvas one, a kind the Public routes do not serve."""
    gateway, _chats = seeded
    made = {
        "markdown": _dashboard_post(
            gateway,
            "/api/artifacts",
            {"name": "Parity notes", "content": "# notes", "kind": "markdown"},
        )["slug"],
        "canvas": _dashboard_post(
            gateway,
            "/api/artifacts",
            {"name": "Parity board", "content": '{"nodes": [], "edges": []}', "kind": "canvas"},
        )["slug"],
    }
    for text in ("# notes v2", "# notes v3"):
        changed = gateway.owner_call(
            "PATCH", f"/v1/crew/artifacts/{made['markdown']}", {"content": text}
        )
        assert changed.status == 200, changed.status
    return made


def _pair(gateway: Gateway, api_target: str, owner_target: str) -> tuple[Any, Any]:
    """The /api body and the Owner body, read between two /api reads that agree."""
    pair: list[Any] = []

    def still() -> bool:
        first = gateway.owner_as_dashboard("GET", api_target)
        owner = gateway.owner_call("GET", owner_target)
        again = gateway.owner_as_dashboard("GET", api_target)
        assert (first.status, owner.status, again.status) == (200, 200, 200)
        pair[:] = [json.loads(first.body), json.loads(owner.body)]
        return json.loads(again.body) == pair[0]

    wait_until(
        still,
        timeout=FALLBACK_TIMEOUT_SECS,
        interval=0.5,
        describe=lambda: f"the dashboard's read kept changing\n{gateway.diagnostics()}",
    )
    return pair[0], pair[1]


@pytest.mark.parametrize("kind", ["markdown", "canvas"])
def test_the_owner_versions_are_the_dashboards(
    seeded: tuple[Gateway, dict[str, str]], library: dict[str, str], kind: str
) -> None:
    gateway, _chats = seeded
    slug = library[kind]
    legacy, owner = _pair(
        gateway,
        f"/api/artifacts/{slug}/versions",
        f"/v1/crew/owner/artifacts/{slug}/versions",
    )
    assert owner == legacy
    assert owner["versions"] == ([1, 2, 3] if kind == "markdown" else [1])


# ── the library list and an artifact's comments: the Owner routes against /api ──


@pytest.fixture(scope="module")
def annotated(seeded: tuple[Gateway, dict[str, str]], library: dict[str, str]) -> dict[str, str]:
    """The library made richer: a folder, a pin, a tag, and on the markdown artifact an
    anchored comment with a reply, a resolved thread and a document-level one."""
    gateway, _chats = seeded
    md, board = library["markdown"], library["canvas"]
    folder_id = str(
        _dashboard_post(gateway, "/api/artifact-folders", {"name": "Parity folder"})["id"]
    )
    for target, patch in (
        (f"/api/artifacts/{md}/folder", {"folder": folder_id}),
        (f"/api/artifacts/{md}", {"tags": ["parity"]}),
        (f"/api/artifacts/{board}/pin", {"pinned": True}),
    ):
        reply = gateway.owner_as_dashboard("PATCH", target, patch)
        assert reply.status == 200, (target, patch, reply.status)
    anchored = _dashboard_post(
        gateway,
        f"/api/artifacts/{md}/comments",
        {"text": "Is this the title?", "anchor": {"quote": "notes", "prefix": "# ", "suffix": ""}},
    )
    root_id = str(anchored["comment"]["id"])
    _dashboard_post(
        gateway, f"/api/artifacts/{md}/comments/{root_id}/reply", {"text": "Yes, it is."}
    )
    resolved = _dashboard_post(gateway, f"/api/artifacts/{md}/comments", {"text": "Done one"})
    done_id = str(resolved["comment"]["id"])
    _dashboard_post(gateway, f"/api/artifacts/{md}/comments/{done_id}/resolve", {})
    _dashboard_post(gateway, f"/api/artifacts/{md}/comments", {"text": "A note on the page"})
    return {"folder": folder_id, **library}


@pytest.mark.parametrize(
    "query",
    [
        "",
        "?kind=canvas",
        "?tag=parity",
        "?q=Parity",
        "?q=notes&content=1&snippet=1",
        "?source=chat",
        "?pinned=1",
        "?pinned=0",
        "?folder={folder}",
        "?folder=",
        "?session=dashboard:ui",
        "?touched_by=dashboard:ui",
        "?chat_folder=no-such-folder",
    ],
)
def test_the_owner_library_is_the_dashboards(
    seeded: tuple[Gateway, dict[str, str]], annotated: dict[str, str], query: str
) -> None:
    gateway, _chats = seeded
    query = query.format(folder=annotated["folder"])
    legacy, owner = _pair(gateway, f"/api/artifacts{query}", f"/v1/crew/owner/artifacts{query}")
    assert owner == legacy
    if not query:
        slugs = {row["slug"] for row in owner["artifacts"]}
        assert {annotated["markdown"], annotated["canvas"]} <= slugs


@pytest.mark.parametrize("query", ["", "?include_app_comments=1", "?exclude_resolved=1"])
def test_the_owner_comments_are_the_dashboards(
    seeded: tuple[Gateway, dict[str, str]], annotated: dict[str, str], query: str
) -> None:
    gateway, _chats = seeded
    slug = annotated["markdown"]
    legacy, owner = _pair(
        gateway,
        f"/api/artifacts/{slug}/comments{query}",
        f"/v1/crew/owner/artifacts/{slug}/comments{query}",
    )
    assert owner == legacy
    expected = 3 if query == "?exclude_resolved=1" else 4
    assert len(owner["comments"]) == expected, owner
    assert any(c.get("anchor") for c in owner["comments"]), owner


@pytest.fixture(scope="module")
def goals_gateway() -> Iterator[Gateway]:
    """A gateway of its own for the goal reads: they need no chat turn."""
    with _booted("minimal") as (handle, _client):
        yield Gateway(handle)


def _goal_targets(gateway: Gateway) -> tuple[str, str, str]:
    """The /api goals route and its Owner twin for the roster's first Bot, and its name."""
    slug, name = gateway.owner_bot
    member = urllib.parse.urlencode({"member": name})
    quoted = urllib.parse.quote(slug, safe="")
    return f"/api/members/{quoted}/goals?{member}", f"/v1/crew/owner/bots/{quoted}/goals", name


def test_the_owner_goal_record_and_its_readings_are_the_dashboards(
    goals_gateway: Gateway,
) -> None:
    gateway = goals_gateway
    api, owner, name = _goal_targets(gateway)
    gateway.bot_goal_record()
    # A second reading, written as the Goals tab writes it: through the dashboard's cookie.
    krs = gateway.bot_goal_record()["key_results"]
    items = [{"id": k["id"], "text": k["text"], "target": k["target"], "current": "7"} for k in krs]
    wrote = gateway.owner_as_dashboard(
        "PUT", owner + "/key-results", {"member": name, "items": items}
    )
    assert wrote.status == 200, wrote.body
    legacy, served = _pair(gateway, api, owner + "?" + api.split("?", 1)[1])
    assert served == legacy
    assert served["key_results"][0]["current"] == "7"
    assert [r["value"] for r in served["key_results"][0]["readings"]][-1] == "7"


def test_a_goal_the_tab_writes_through_the_owner_route_reads_back_on_api(
    goals_gateway: Gateway,
) -> None:
    gateway = goals_gateway
    api, owner, name = _goal_targets(gateway)
    wrote = gateway.owner_as_dashboard(
        "PUT", owner + "/long-term", {"member": name, "long_term": "Parity goal"}
    )
    assert wrote.status == 200, wrote.body
    body = json.loads(wrote.body)
    read = json.loads(gateway.owner_as_dashboard("GET", api).body)
    assert body["goal_id"] in [g["id"] for g in read["goals"] if g["text"] == "Parity goal"]


@pytest.mark.parametrize(
    "difference",
    [
        pytest.param(name, marks=pytest.mark.xfail(strict=True, reason=reason))
        for name, (reason, _check) in sorted(KNOWN_DIFFERENCES.items())
    ],
)
def test_a_known_difference_still_holds(
    seeded: tuple[Gateway, dict[str, str]], difference: str
) -> None:
    gateway, chats = seeded
    chat_id = _chat_ids(gateway, _dashboard_rows(gateway))[chats["talked"]]
    KNOWN_DIFFERENCES[difference][1](gateway, chat_id)

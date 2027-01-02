"""The decision card cases ``test_crew_api_contract.py`` runs with the preview on.

This gateway turns the ``decision_cards`` preview on in its overlay. The module's main
gateway reads the same routes with it off, its default (their ``CASES``). Each card here is
opened by a Bot's turn with the real ``decision_card`` tool. Not collected: the contract
module imports it, so the CI step that runs that module runs these too.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from e2e import crew_api_contract_spec as spec
from e2e.crew_api_contract_gateway import Gateway
from e2e.crew_api_contract_spec import APP, OWNER, Case
from e2e.test_gateway_boot_matrix import _booted

from kiro_crew.testing.wait import wait_until

CAPABILITIES = "get_v1_crew_capabilities"
LIST = "get_v1_crew_owner_decision_cards"
READ = "get_v1_crew_owner_decision_cards_card_id"
PICTURE = "get_v1_crew_owner_decision_cards_card_id_pictures_name"
ANSWER = "post_v1_crew_owner_decision_cards_card_id_answer"

_ASK = {
    "title": "Which plan do we take?",
    "kind": "choose",
    "answers": [
        {"id": "a", "label": "Plan A", "effect": "The change goes out today."},
        {"id": "b", "label": "Plan B", "effect": "The old copy is deleted.", "final": True},
    ],
}

# The card the current case reads or answers: the check after it looks at the same one.
_card: dict[str, Any] = {}


def _cards(gateway: Any) -> list[dict[str, Any]]:
    reply, _ = gateway.send(spec.operations()[LIST], Case("list", OWNER, 200))
    assert reply.status == 200, f"{reply.status}\n{gateway.diagnostics()}"
    return list(json.loads(reply.body)["data"])


def _open_card(gateway: Any) -> dict[str, str]:
    """A card that waits: the one there is, else one a Bot's turn opens now."""
    waiting = _cards(gateway)
    if not waiting:
        slug, _ = gateway.owner_bot
        thread = gateway._dashboard("POST", f"/api/members/{slug}/thread", {})
        call = {"server": "kirocrew-mate", "tool": "decision_card", "arguments": _ASK}
        sent = {"slot": thread["slot_key"], "message": f"[[MCP_CALL:{json.dumps(call)}]]"}
        gateway._dashboard("POST", "/api/chat?ws=1", sent)
        waiting = wait_until(lambda: _cards(gateway), describe=gateway.diagnostics)
    _card.clear()
    _card.update(waiting[0], gateway=gateway)
    return {"card_id": _card["id"]}


def _with(**fields: Any) -> Any:
    def body(gateway: Any) -> dict[str, Any]:
        _open_card(gateway)
        return {"chat": _card["chat"], "open_id": _card["open_id"], **fields}

    return body


def _waits(_body: Any) -> None:
    assert [row["id"] for row in _cards(_card["gateway"])] == [_card["id"]]


def _is_answered(body: Any) -> None:
    assert (body["card_id"], body["state"], body["already"]) == (_card["id"], "answered", False)
    assert _cards(_card["gateway"]) == []


def _is_on(body: Any) -> None:
    assert body["features"]["decision_cards"] is True, body["features"]


def _is_the_card(body: Any) -> None:
    assert body["title"] == _ASK["title"], body
    assert [(a["id"], a["final"]) for a in body["answers"]] == [("a", False), ("b", True)], body


_CHOOSE_A = _with(action="choose", answer_id="a")
_NO_CARD = {"card_id": "0" * 32}

ON_CASES: list[tuple[str, Case]] = [
    (CAPABILITIES, Case("the owner reads decision_cards as on", OWNER, 200, check=_is_on)),
    (LIST, Case("the owner lists the cards", OWNER, 200)),
    (LIST, Case("a limit of 0 is refused", OWNER, 400, "invalid_request", query={"limit": "0"})),
    (LIST, Case("an app is refused", APP, 403, "owner_only")),
    (READ, Case("the owner reads a card", OWNER, 200, path=_open_card, check=_is_the_card)),
    (READ, Case("an unknown card", OWNER, 404, "decision_card_not_found", path=_NO_CARD)),
    (READ, Case("an app is refused", APP, 403, "owner_only", path=_open_card)),
    (
        PICTURE,
        Case(
            "a picture the card does not name",
            OWNER,
            404,
            "decision_card_not_found",
            path=lambda g: {**_open_card(g), "name": "0" * 32 + ".webp"},
        ),
    ),
    (
        ANSWER,
        Case(
            "an app cannot answer a card that waits",
            APP,
            403,
            "owner_only",
            json=_CHOOSE_A,
            path=_open_card,
            check=_waits,
        ),
    ),
    (
        ANSWER,
        Case(
            "a final answer that was not confirmed",
            OWNER,
            400,
            "decision_final_unconfirmed",
            json=_with(action="choose", answer_id="b"),
            path=_open_card,
            check=_waits,
        ),
    ),
    (
        ANSWER,
        Case(
            "an answer of another open",
            OWNER,
            404,
            "decision_card_not_found",
            json=lambda g: {**_CHOOSE_A(g), "open_id": "another"},
            path=_open_card,
            check=_waits,
        ),
    ),
    (
        ANSWER,
        Case(
            "the owner chooses an answer",
            OWNER,
            200,
            json=_CHOOSE_A,
            path=_open_card,
            check=_is_answered,
        ),
    ),
    (
        ANSWER,
        Case(
            "the owner replies in their own words",
            OWNER,
            200,
            json=_with(action="reply", text="Neither, wait a day."),
            path=_open_card,
            check=_is_answered,
        ),
    ),
    (
        ANSWER,
        Case(
            "the owner declines",
            OWNER,
            200,
            json=_with(action="decline"),
            path=_open_card,
            check=_is_answered,
        ),
    ),
]


def _preview_on(env: dict[str, str], _cwd: Path) -> None:
    """Turn ``decision_cards`` on, merged into any overlay the harness wrote.

    The fake engine starts the card tool's server as an engine does, under a sandbox. A
    host that cannot nest one would refuse it, so this gateway may start it without.
    """
    path = Path(env["KIROCREW_HOME"]) / "config.local.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    data.setdefault("dashboard", {}).setdefault("feature_previews", {})["decision_cards"] = True
    data.setdefault("agent", {})["sandbox_allow_unsandboxed_exec"] = True
    path.write_text(json.dumps(data), encoding="utf-8")


@contextmanager
def booted_with_decision_cards_on() -> Iterator[Gateway]:
    """A contract gateway with decision cards on."""
    with _booted("minimal", before_spawn=_preview_on) as (handle, _client):
        served = Gateway(handle)
        try:
            yield served
        finally:
            served.settle()

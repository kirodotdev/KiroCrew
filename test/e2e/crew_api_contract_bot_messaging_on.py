"""The bot messaging cases ``test_crew_api_contract.py`` runs with the preview on.

This gateway turns the ``bot_messaging`` preview on in its overlay. The module's main
gateway reads the same routes with it off, its default (their ``CASES``); here each
route answers once the chat server listens: a read of what exists, a write, and
an unknown id that answers 404 ``not_found``. Not collected: the contract module
imports it, so the CI step that runs that module runs these too.
"""

from __future__ import annotations

import functools
import itertools
import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from e2e import crew_api_contract_spec as spec
from e2e.crew_api_contract_gateway import Gateway
from e2e.crew_api_contract_spec import OWNER, Case
from e2e.test_gateway_boot_matrix import _booted

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

STATUS = "get_v1_crew_bot_messaging_status"
CHANNELS = "post_v1_crew_bot_messaging_channels"
POST_MESSAGE = "post_v1_crew_bot_messaging_conversations_conversation_id_messages"


def _send(gateway: Gateway, operation_id: str, case: Case) -> Any:
    reply, _ = gateway.send(spec.operations()[operation_id], case)
    assert reply.status == case.status, f"{operation_id} -> {reply.status}: {reply.body[:300]!r}"
    return json.loads(reply.body) if reply.body else None


@functools.lru_cache(maxsize=None)
def _channel(gateway: Gateway) -> str:
    """One channel this module's cases read and write, made on first use."""
    made = _send(gateway, CHANNELS, Case("make", OWNER, 201, json={"name": "contract"}))
    return str(made["id"])


def _message(gateway: Gateway) -> str:
    case = Case(
        "post", OWNER, 201, json={"text": "hi"}, path=lambda g: {"conversation_id": _channel(g)}
    )
    return str(_send(gateway, POST_MESSAGE, case)["id"])


#: Each make of a channel asks a name no earlier make on this gateway used.
_MADE = itertools.count(1)


def _fresh_channel(gateway: Any) -> dict[str, str]:
    return {"name": f"contract-made-{next(_MADE)}"}


def _in_channel(**extra: Any) -> Any:
    return lambda g: {"conversation_id": _channel(g), **extra}


UNKNOWN = {"conversation_id": "no-such-conversation", "message_id": "1", "name": "eyes"}

ON_CASES: list[tuple[str, Case]] = [
    (STATUS, Case("the owner reads the status", OWNER, 200)),
    ("get_v1_crew_bot_messaging_users", Case("the owner reads the users", OWNER, 200)),
    ("get_v1_crew_bot_messaging_conversations", Case("the owner lists conversations", OWNER, 200)),
    (CHANNELS, Case("the owner makes a channel", OWNER, 201, json=_fresh_channel)),
    (POST_MESSAGE, Case("the owner posts", OWNER, 201, json={"text": "hello"}, path=_in_channel())),
    (
        POST_MESSAGE,
        Case(
            "an unknown conversation is not found",
            OWNER,
            404,
            "not_found",
            json={"text": "x"},
            path=UNKNOWN,
        ),
    ),
    (
        "get_v1_crew_bot_messaging_conversations_conversation_id_messages",
        Case("the owner reads a channel's messages", OWNER, 200, path=_in_channel()),
    ),
    (
        "get_v1_crew_bot_messaging_conversations_conversation_id_messages",
        Case("an unknown conversation is not found", OWNER, 404, "not_found", path=UNKNOWN),
    ),
    (
        "post_v1_crew_bot_messaging_conversations_conversation_id_read",
        Case("the owner marks a channel read", OWNER, 204, path=_in_channel()),
    ),
    (
        "post_v1_crew_bot_messaging_conversations_conversation_id_read",
        Case("an unknown conversation is not found", OWNER, 404, "not_found", path=UNKNOWN),
    ),
    (
        "put_v1_crew_bot_messaging_conversations_conversation_id_messages_message_id_reactions_name",
        Case(
            "the owner reacts",
            OWNER,
            204,
            path=lambda g: {
                "conversation_id": _channel(g),
                "message_id": _message(g),
                "name": "eyes",
            },
        ),
    ),
    (
        "put_v1_crew_bot_messaging_conversations_conversation_id_messages_message_id_reactions_name",
        Case("an unknown conversation is not found", OWNER, 404, "not_found", path=UNKNOWN),
    ),
    (
        "delete_v1_crew_bot_messaging_conversations_conversation_id_messages_message_id_reactions_name",
        Case("an unknown conversation is not found", OWNER, 404, "not_found", path=UNKNOWN),
    ),
    (
        "put_v1_crew_bot_messaging_conversations_conversation_id_members_member",
        Case(
            "an unknown member is not found",
            OWNER,
            404,
            "not_found",
            path=_in_channel(member="nobody"),
        ),
    ),
    (
        "delete_v1_crew_bot_messaging_conversations_conversation_id_members_member",
        Case(
            "removing someone not in it changes nothing",
            OWNER,
            204,
            path=_in_channel(member="nobody"),
        ),
    ),
    (
        "put_v1_crew_bot_messaging_conversations_conversation_id_bots_bot_listen",
        Case(
            "an unknown bot is not found",
            OWNER,
            404,
            "not_found",
            json={"mode": "all"},
            path=_in_channel(bot="nobody"),
        ),
    ),
    (
        "put_v1_crew_bot_messaging_bots_bot_home",
        Case("an unknown bot is not found", OWNER, 404, "not_found", path={"bot": "nobody"}),
    ),
]


def _preview_on(env: dict[str, str], _cwd: Path) -> None:
    """Turn ``bot_messaging`` on, merged into any overlay the harness wrote."""
    path = Path(env["KIROCREW_HOME"]) / "config.local.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    data.setdefault("dashboard", {}).setdefault("feature_previews", {})["bot_messaging"] = True
    path.write_text(json.dumps(data), encoding="utf-8")


@contextmanager
def booted_with_the_preview_on() -> Iterator[Gateway]:
    """A contract gateway with bot messaging on, handed over once its server listens."""
    with _booted("minimal", before_spawn=_preview_on) as (handle, _client):
        served = Gateway(handle)

        def listening() -> bool:
            reply, _ = served.send(spec.operations()[STATUS], Case("status", OWNER, 200))
            return reply.status == 200 and json.loads(reply.body).get("connected") is True

        # 503 "bot messaging is starting" is the answer only until the server listens.
        wait_until(listening, timeout=FALLBACK_TIMEOUT_SECS, describe=served.diagnostics)
        try:
            yield served
        finally:
            served.settle()

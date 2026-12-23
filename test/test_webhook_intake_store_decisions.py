"""Inbound webhook decisions for each shape of token store, pinned end to end.

``POST /api/hooks/agent`` is a trust boundary. The automations inventory reads
the same token store through ``webhooks.token_rows`` / ``webhooks.stored_switch``,
split out of ``WebhookTokenStore._load`` / ``is_switch_on`` so both read it one
way; this pins that intake answers exactly as before for every store shape: a
normal store, one saved with a UTF-8 byte-order mark, one with a token row that
lost its hash, no store, an unreadable store, and the switch off. Each case
records whether the valid token is accepted and what a wrong token gets.

The file uses only interfaces ``main`` already had, so the same cases run
against the code before the split and must give the same answers.
"""

from __future__ import annotations

import json

import pytest
from webhooks_api_helpers import wired_fixture  # noqa: F401
from webhooks_api_helpers import _payload, _req

from kiro_crew import webhooks
from kiro_crew.dashboard.handlers import hooks as H


def _store_with_token() -> tuple[webhooks.WebhookTokenStore, str, str]:
    store = webhooks.token_store()
    raw, _secret, entry = store.create("ci runner")
    return store, raw, entry["id"]


def _shape(store: webhooks.WebhookTokenStore, shape: str) -> None:
    if shape == "normal":
        return
    if shape == "bom":
        store.path.write_bytes(b"\xef\xbb\xbf" + store.path.read_bytes())
    elif shape == "damaged_row":
        doc = json.loads(store.path.read_text(encoding="utf-8"))
        doc["tokens"][0].pop("token_hash")
        store.path.write_text(json.dumps(doc), encoding="utf-8")
    elif shape == "missing":
        store.path.unlink()
    elif shape == "unreadable":
        store.path.write_text("{truncated", encoding="utf-8")
    elif shape == "switch_off":
        store.set_switch(False)
    else:
        raise AssertionError(shape)


async def _wrong_token_answer() -> tuple[int, str]:
    resp = await H.api_hooks_agent(
        _req(
            "POST",
            "/api/hooks/agent",
            {"message": "hi"},
            headers={"Authorization": "Bearer kc_whk_not_a_real_token"},
        )
    )
    body = await _payload(resp)
    return resp.status, str(body.get("code") or body.get("error") or "")


def _valid_token_verdict(store: webhooks.WebhookTokenStore, raw: str, token_id: str) -> str:
    try:
        got = store.verify(raw, stamp_used=False)
    except webhooks.WebhookStoreUnreadable:
        return "refused"
    return "accepted" if got == token_id else "rejected"


#: shape -> (valid token, is the switch on, wrong token's status, its code or error).
EXPECTED = {
    "normal": ("accepted", True, 401, "unauthorized"),
    "bom": ("accepted", True, 401, "unauthorized"),
    "damaged_row": ("refused", True, 503, "webhooks_unavailable"),
    "missing": ("rejected", True, 401, "unauthorized"),
    "unreadable": ("refused", None, 503, "webhooks_unavailable"),
    "switch_off": ("accepted", False, 503, "webhooks_disabled"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", list(EXPECTED))
async def test_intake_answers_each_store_shape_as_before(wired, shape) -> None:
    store, raw, token_id = _store_with_token()
    _shape(store, shape)
    verdict, switch, status, code = EXPECTED[shape]

    assert _valid_token_verdict(store, raw, token_id) == verdict
    try:
        switch_on: bool | None = store.is_switch_on()
    except webhooks.WebhookStoreUnreadable:
        switch_on = None
    assert switch_on is switch
    assert await _wrong_token_answer() == (status, code)

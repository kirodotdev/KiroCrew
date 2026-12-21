"""``POST /v1/crew/memory/recall``: the owner recalls; an app needs both memory entitlements.

The suite's app is a local grant given no entitlement, so it is refused before the
handler runs, naming the first entitlement it lacks. For the owner's case two Global
memory facts are written first into the booted gateway's own Global store (its
``memory.db``, the file recall reads): one holding a credential, which comes back
withheld whole, and one without, which comes back with its text as stored. Both come
back with only their kind as ``source``. The dashboard's memory write is not used: it
needs a recognised chat session.
"""

from __future__ import annotations

import json
from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case

from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.vector_memory import VectorMemoryStore

#: A generated token of a credential's shape, so the source holds no such literal.
SECRET = github_classic(seed=61)
DEPLOY_FACT = "user.contract_recall_deploy_key"
DEPLOY_TEXT = f"The user deploys zeppelinvim with the key {SECRET}"
CLEAN_KEY = "user.contract_recall_editor"
CLEAN_VALUE = "The user edits with zeppelinvim"
SOURCE = "dashboard:chat-contract-recall"
#: What the handler returns for a whole row that holds a credential.
WITHHELD = "[REDACTED: withheld memory]"


def _write_facts(gateway: Any) -> None:
    store = VectorMemoryStore(db_path=gateway.home / "memory.db")
    store.init()
    try:
        assert store.set_semantic(DEPLOY_FACT, DEPLOY_TEXT, 1, SOURCE) is None
        assert store.set_semantic(CLEAN_KEY, CLEAN_VALUE, 1, SOURCE) is None
    finally:
        store.close()


def _the_facts_come_back_redacted(body: dict) -> None:
    rows = body["results"]
    assert rows, "the facts written before the call were not recalled"
    for row in rows:
        assert set(row) == {"text", "source", "score"}
        assert row["source"] in {"fact", "episode"}
    # Both facts are short, so neither is cut to "[REDACTED: truncated memory]".
    (withheld,) = [row for row in rows if row["text"] == WITHHELD]
    assert withheld["source"] == "fact"
    (clean,) = [row for row in rows if CLEAN_VALUE in row["text"]]
    assert clean["source"] == "fact" and "[REDACTED" not in clean["text"]
    text = json.dumps(body)
    assert SECRET not in text and "deploys zeppelinvim" not in text
    assert SOURCE not in text and "chat-contract-recall" not in text


CASES = [
    Case(
        "an app without the entitlements is refused",
        APP,
        403,
        "entitlement_required",
        json={"query": "zeppelinvim editor"},
    ),
    Case(
        "the owner recalls Global memory facts, redacted, with their kind as source",
        OWNER,
        200,
        json={"query": "zeppelinvim editor"},
        before=_write_facts,
        check=_the_facts_come_back_redacted,
    ),
    Case(
        "a body with a field the request does not name is refused",
        OWNER,
        400,
        "invalid_request",
        json={"query": "zeppelinvim editor", "store": "alice"},
    ),
]

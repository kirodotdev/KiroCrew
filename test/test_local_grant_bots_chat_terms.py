"""What a local grant records about ``bots:chat``, and which Bots it may run a turn with."""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
from typing import Any
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest

from kiro_crew.dashboard import local_authorization as la

VERIFIER = "v" * 43
CHALLENGE = (
    base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()
)
REDIRECT = "http://127.0.0.1:53124/callback"
ISSUER = "http://127.0.0.1:5476"
SUBJECT = "U_HOST_OWNER"
BOT = "reviewer"
ROSTER = {BOT: "member-1"}


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "local-grants" / "state.json"


@pytest.fixture
def store(path: Path, clock: Clock, monkeypatch) -> la.LocalAuthorization:
    monkeypatch.setattr(la, "sel", lambda: Mock(spec=["log_api_access"]))
    return la.LocalAuthorization(path, b"k" * 32, clock)


def _ask(scope: str) -> dict[str, str]:
    return {
        "response_type": "code",
        "client_id": "notely-desktop",
        "client_name": "Notely",
        "redirect_uri": REDIRECT,
        "scope": scope,
        "state": "xyz",
        "code_challenge": CHALLENGE,
        "code_challenge_method": "S256",
    }


def _grant(
    store: la.LocalAuthorization,
    clock: Clock,
    scope: str,
    *,
    name_scopes: bool = True,
    memory: str | None = None,
) -> tuple[str, str]:
    """A grant for *scope* with the one Bot given: its request id and its grant id.

    The owner names every scope asked for unless *name_scopes* is off."""
    ask = _ask(scope)
    kind, view = store.authorize(ask, [BOT])
    assert kind == "created"
    request_id = str(view["request_id"])
    store.decide(
        request_id,
        True,
        scope.split() if name_scopes else None,
        bots=[BOT],
        identities=ROSTER,
        memory=memory,
        caller=SUBJECT,
    )
    clock.now += la.POLL_INTERVAL_SECS
    kind, location = store.authorize({**ask, "request_id": request_id}, [BOT])
    assert kind == "redirect"
    code = parse_qs(urlsplit(location).query)["code"][0]
    tokens = store.exchange_code("notely-desktop", code, REDIRECT, VERIFIER, ISSUER)
    return request_id, str(tokens["grant_id"])


def _stored(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def test_a_grant_given_bots_chat_keeps_the_terms_and_may_run_its_bot(store, clock, path):
    _request_id, grant_id = _grant(store, clock, "responses:write bots:chat")

    assert _stored(path)["grants"][grant_id]["bots_chat_terms"] == la.BOTS_CHAT_TERMS
    assert store.bots_a_turn_may_run(grant_id, ROSTER) == [BOT]


def test_a_grant_recorded_without_the_terms_runs_no_bot_and_still_lists_it(store, clock, path):
    _request_id, grant_id = _grant(store, clock, "responses:write bots:chat")
    state = _stored(path)
    del state["grants"][grant_id]["bots_chat_terms"]
    path.write_text(json.dumps(state), encoding="utf-8")

    assert store.bots_a_turn_may_run(grant_id, ROSTER) == []
    assert store.bots_in_range(grant_id, ROSTER) == [BOT]


def test_a_grant_that_lists_a_bot_for_bots_read_runs_none(store, clock, path):
    _request_id, grant_id = _grant(store, clock, "responses:write bots:read")

    assert _stored(path)["grants"][grant_id]["bots_chat_terms"] is None
    assert store.bots_a_turn_may_run(grant_id, ROSTER) == []
    assert store.bots_in_range(grant_id, ROSTER) == [BOT]


def test_a_revoked_grant_and_an_unknown_one_run_no_bot(store, clock):
    _request_id, grant_id = _grant(store, clock, "responses:write bots:chat")
    store.revoke_grant(grant_id, caller=SUBJECT)

    assert store.bots_a_turn_may_run(grant_id, ROSTER) == []
    assert store.bots_a_turn_may_run("grt_no_such_grant", ROSTER) == []


def test_an_answer_that_names_no_scope_gives_every_scope_asked_for_but_bots_chat(
    store, clock, path
):
    """``bots:chat`` is given only by naming it: the default never hands a Bot work."""
    request_id, grant_id = _grant(
        store, clock, "responses:write bots:chat bots:read", name_scopes=False
    )

    assert _stored(path)["requests"][request_id]["granted_scopes"] == [
        "responses:write",
        "bots:read",
    ]
    grant = _stored(path)["grants"][grant_id]
    assert grant["scopes"] == ["responses:write", "bots:read"]
    assert grant["bots_chat_terms"] is None and grant["memory"] is None
    assert store.bots_a_turn_may_run(grant_id, ROSTER) == []


def test_an_answer_that_names_no_scope_for_bots_chat_alone_gives_nothing(store):
    _kind, view = store.authorize(_ask("bots:chat"), [BOT])

    with pytest.raises(la.ScopesNotRequested):
        store.decide(str(view["request_id"]), True, bots=[BOT], identities=ROSTER, caller=SUBJECT)


@pytest.mark.parametrize(
    ("given", "kept"),
    [(None, "read"), ("read", "read"), ("read_write", "read_write"), ("none", "none")],
)
def test_a_bots_chat_grant_keeps_its_memory_setting(store, clock, path, given, kept):
    _request_id, grant_id = _grant(store, clock, "responses:write bots:chat", memory=given)

    assert _stored(path)["grants"][grant_id]["memory"] == kept
    assert store.memory_setting(grant_id) == kept


def test_a_grant_without_bots_chat_keeps_no_memory_setting(store, clock, path):
    _request_id, grant_id = _grant(store, clock, "responses:write bots:read", memory="read_write")

    assert _stored(path)["grants"][grant_id]["memory"] is None
    assert store.memory_setting(grant_id) == "none"


def test_a_memory_setting_nobody_knows_is_refused_and_reads_as_none(store, clock, path):
    _kind, view = store.authorize(_ask("responses:write bots:chat"), [BOT])
    with pytest.raises(la.MemorySettingUnknown):
        store.decide(str(view["request_id"]), True, memory="write", caller=SUBJECT)
    assert store.request(str(view["request_id"]))["status"] == "pending"

    _request_id, grant_id = _grant(store, clock, "responses:write bots:chat")
    state = _stored(path)
    state["grants"][grant_id]["memory"] = "everything"
    path.write_text(json.dumps(state), encoding="utf-8")

    assert store.memory_setting(grant_id) == "none"
    assert store.memory_setting("grt_no_such_grant") == "none"


def test_a_revoked_expired_or_unknown_grants_memory_reads_as_none(store, clock, path):
    """The setting fails closed: only a grant that works now has one."""
    _request_id, revoked = _grant(store, clock, "responses:write bots:chat", memory="read_write")
    _request_id, marked = _grant(store, clock, "responses:write bots:chat", memory="read_write")
    _request_id, expired = _grant(store, clock, "responses:write bots:chat", memory="read_write")
    assert store.memory_setting(revoked) == store.memory_setting(expired) == "read_write"

    store.revoke_grant(revoked, caller=SUBJECT)
    assert store.memory_setting(revoked) == "none"
    # A record marked revoked that still names its setting reads as none too.
    state = _stored(path)
    state["grants"][marked]["status"] = "revoked"
    path.write_text(json.dumps(state), encoding="utf-8")
    assert store.memory_setting(marked) == "none"
    assert store.memory_setting(expired) == "read_write"

    clock.now += la.REFRESH_IDLE_SECS + 1
    assert store.memory_setting(expired) == "none"
    assert store.memory_setting("grt_no_such_grant") == "none"


def test_the_bots_chat_notice_is_the_text_the_maintainer_accepted():
    """The owner reads this text before giving ``bots:chat``; a change to it needs a maintainer's word."""
    assert la.BOTS_CHAT_NOTICE == (
        "With bots:chat this app can give work to the Bots you select and read their answers. "
        "The conversation is the app's own, never the Bot's private chat. The Bot uses its own tools, "
        "and every tool call waits for your answer: nothing runs because it was approved before. "
        "When nobody answers, the Bot replies and does not act. The memory setting says what the Bot "
        "does with its own memory: read (it reads its memory and the conversation changes none of it), "
        "read_write (the conversation can also become part of its memory) or none (it neither reads "
        "nor writes it). Left out, it is read."
    )

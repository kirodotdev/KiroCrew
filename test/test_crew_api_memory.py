"""``POST /v1/crew/memory/recall`` and the Global memory switch it needs.

Two layers, as in ``test_crew_api_knowledge``. Token auth is driven with the app
credential a real local authorization issued, to show which credentials reach the
handler. The handler is then called with exactly what token auth published, over a
real Global memory store in this test's own directory, recalled the way the dashboard
recalls it.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest
import test_crew_api_app_credential as kit
import yaml
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from crew_api_published_credential import (  # noqa: F401 -- autouse fixture
    published_credential_holds,
)
from jsonschema import Draft202012Validator
from token_auth_helpers import clear_nonces  # noqa: F401 -- autouse fixture

from kiro_crew import memory_v2
from kiro_crew.dashboard import crew_api_auth
from kiro_crew.dashboard import crew_api_memory as cm
from kiro_crew.dashboard import crew_api_memory_terms as terms
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import route_access
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY, ROUTES
from kiro_crew.dashboard.routes import crew_api
from kiro_crew.testing.synthetic_credentials import github_classic, synth
from kiro_crew.vector_memory import VectorMemoryStore

audit, clock, store = kit.audit, kit.clock, kit.store

OWNER = "U_HOST_OWNER"
SCOPE = "memory:read"
BOTH = ("memory.read", "memory.global")
_SPEC = Path(__file__).resolve().parents[1] / "docs/request-for-change/assets/crew-api"
_COMPONENTS = yaml.safe_load((_SPEC / "components.yaml").read_text(encoding="utf-8"))["components"]
_PATHS = yaml.safe_load((_SPEC / "crew-public.yaml").read_text(encoding="utf-8"))["paths"]
#: A generated token of a credential's shape, so the source holds no such literal.
SECRET = github_classic(seed=47)


@pytest.fixture
def memory(tmp_path: Path, monkeypatch):
    """A real Global memory store, the store names the route opened, and its audit rows."""
    tier = VectorMemoryStore(db_path=tmp_path / "memory.db", embedding_dim=2)
    tier.init()
    tier._faiss_index = None
    tier._dedup_threshold = 1.01  # no write is a near-duplicate of another
    # No embedding model: recall matches by words, so a query decides what it finds.
    tier.embed_fn = None
    seen = SimpleNamespace(tier=tier, opened=[], audit=Mock(spec=["log_api_access"]))

    async def _open(state, name):
        seen.opened.append(name)
        return tier

    monkeypatch.setattr(cm, "vector_memory_for_store", _open)
    monkeypatch.setattr(cm, "sel", lambda: seen.audit)
    yield seen
    tier.close()


def _fact(memory, key: str, text: object, source: str = "dashboard:chat-1") -> None:
    assert memory.tier.set_semantic(key, text, 1, source) is None


def _episode(memory, text: str) -> None:
    assert memory.tier.write_episodic(text, embedding=[1, 0])


def _grant(
    store: la.LocalAuthorization,
    clock,
    entitlements: tuple[str, ...] = BOTH,
    *,
    switch: bool = True,
    asked: tuple[str, ...] = BOTH,
    scope: str = SCOPE,
) -> dict:
    """The tokens of a grant whose app asked for *scope* with *asked*; the owner gives
    *entitlements* and turns the Global memory switch on when *switch*."""
    ask = {
        "response_type": "code",
        "client_id": kit.CLIENT,
        "client_name": "Notely",
        "redirect_uri": kit.REDIRECT,
        "scope": scope,
        "entitlements": " ".join(asked),
        "state": "xyz",
        "code_challenge": kit.CHALLENGE,
        "code_challenge_method": "S256",
    }
    kind, view = store.authorize(ask)
    assert kind == "created"
    request_id = str(view["request_id"])
    store.decide(
        request_id,
        True,
        None,
        entitlements=list(entitlements),
        memory_global=switch,
        caller=OWNER,
    )
    clock.now += la.POLL_INTERVAL_SECS
    kind, location = store.authorize({**ask, "request_id": request_id})
    assert kind == "redirect"
    code = parse_qs(urlsplit(location).query)["code"][0]
    return store.exchange_code(kit.CLIENT, code, kit.REDIRECT, kit.VERIFIER, kit.ISSUER)


def _request(body: Any = None, *, raw: bytes | None = None, length: bool = True, user=OWNER):
    app = web.Application()
    app["state"] = SimpleNamespace(owner_id=OWNER, _slots={})
    data = raw if raw is not None else json.dumps(body).encode()
    headers = {"Content-Length": str(len(data))} if length else {}
    request = make_mocked_request("POST", cm.PATH, headers=headers, app=app)
    # The body as aiohttp keeps one it has read.
    request._read_bytes = data
    request["app"] = ""
    request["user"] = user
    return request


def _as_app(request: web.Request, store: la.LocalAuthorization, tokens: dict) -> web.Request:
    """*request* as token auth publishes a verified app credential on it."""
    credential = store.verify(tokens["access_token"])
    assert credential is not None
    request["user"] = f"app:{credential.grant_id}"
    request["app"] = f"local-grant:{credential.grant_id}"
    request["is_dashboard_user"] = False
    request[CREDENTIAL_KEY] = credential
    return request


async def _recall(request: web.Request) -> tuple[int, Any]:
    response = await cm.api_memory_recall(request)
    assert response.headers["X-Request-Id"].startswith("req_")
    assert response.headers["Crew-API-Version"] == "1.0"
    return response.status, json.loads(response.body)


def _valid(body: Any) -> None:
    Draft202012Validator(
        {"$ref": "#/components/schemas/RecallResult", "components": _COMPONENTS}
    ).validate(body)


@pytest.fixture
def app_store(store, monkeypatch):
    """The test's local authorization as the gateway's, which the handler reads."""
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)
    return store


# ── token auth: which credentials reach the handler ──────────────────────────


def test_the_route_serves_an_app_under_its_own_row() -> None:
    assert cm.ROUTE_KEY in crew_api_auth.APP_SERVED_ROUTES
    assert ROUTES[cm.ROUTE_KEY].scopes == frozenset({SCOPE})
    assert ROUTES[cm.ROUTE_KEY].entitlements == BOTH
    assert crew_api_auth.OWNER_ONLY_PUBLIC_ROUTES[cm.PATH] == cm.OPERATION
    access = route_access.ROUTES[cm.ROUTE_KEY]
    assert (access.action, access.tier) == (cm.OPERATION, route_access.PREVIEW)
    app = web.Application()
    crew_api.register(app)
    assert any(r.method == "POST" and r.resource.canonical == cm.PATH for r in app.router.routes())


@pytest.mark.asyncio
async def test_token_auth_admits_an_app_given_both_entitlements(store, clock, audit) -> None:
    tokens = _grant(store, clock)
    resp, request, ran = await kit._send(
        path=cm.PATH, method="POST", headers=kit._bearer(tokens["access_token"])
    )
    assert (resp.status, ran) == (200, True)
    assert kit._published(request)[CREDENTIAL_KEY].grant_id == tokens["grant_id"]


@pytest.mark.asyncio
async def test_token_auth_refuses_an_app_given_memory_read_alone(store, clock, audit) -> None:
    tokens = _grant(store, clock, ("memory.read",), switch=False)
    resp, _seen, ran = await kit._send(
        path=cm.PATH, method="POST", headers=kit._bearer(tokens["access_token"])
    )
    assert (resp.status, ran) == (403, False)
    error = kit._error(resp)
    assert (error["code"], error["entitlement"]) == ("entitlement_required", "memory.global")


@pytest.mark.asyncio
async def test_a_dropped_entitlement_is_refused_on_the_next_call(store, clock, audit) -> None:
    tokens = _grant(store, clock)
    assert store.update(
        tokens["grant_id"], pause=False, bots=None, entitlements=["memory.read"], caller=OWNER
    )
    resp, _seen, ran = await kit._send(
        path=cm.PATH, method="POST", headers=kit._bearer(tokens["access_token"])
    )
    assert (resp.status, ran) == (403, False)
    assert kit._error(resp)["code"] == "entitlement_required"


def test_the_owner_is_told_what_recall_reads_before_answering(store) -> None:
    ask = {
        "response_type": "code",
        "client_id": kit.CLIENT,
        "client_name": "Notely",
        "redirect_uri": kit.REDIRECT,
        "scope": SCOPE,
        "entitlements": " ".join(BOTH),
        "state": "xyz",
        "code_challenge": kit.CHALLENGE,
        "code_challenge_method": "S256",
    }
    kind, view = store.authorize(ask)
    assert kind == "created"
    shown = store.request(str(view["request_id"]))
    assert shown["requested_entitlements"] == list(BOTH)
    assert shown["scope_notices"] == {SCOPE: terms.NOTICE}
    for words in ("Global memory", "private memory", "switch is off", "search at most 600 times"):
        assert words in terms.NOTICE
    # A row holding a credential, also inside a link, is withheld; ordinary links are kept.
    assert "holds a credential, including one inside a link, is withheld whole" in terms.NOTICE
    assert "links removed" not in terms.NOTICE


# ── the switch: only the owner turns it on, and only with what it needs ──────


def _ask(store: la.LocalAuthorization, scope: str = SCOPE, asked=BOTH) -> str:
    kind, view = store.authorize(
        {
            "response_type": "code",
            "client_id": kit.CLIENT,
            "client_name": "Notely",
            "redirect_uri": kit.REDIRECT,
            "scope": scope,
            "entitlements": " ".join(asked),
            "state": "xyz",
            "code_challenge": kit.CHALLENGE,
            "code_challenge_method": "S256",
        }
    )
    assert kind == "created"
    return str(view["request_id"])


def test_the_switch_is_off_unless_the_owner_turns_it_on(store, clock) -> None:
    off = _grant(store, clock, switch=False)
    on = _grant(store, clock)
    assert store.memory_global(off["grant_id"]) is False
    assert store.memory_global(on["grant_id"]) is True
    views = {g["grant_id"]: g for g in store.grants()}
    assert views[off["grant_id"]]["memory_global"] is False
    assert views[on["grant_id"]]["memory_global"] is True
    assert store.memory_global("grt_unknown") is False


@pytest.mark.parametrize(
    ("scope", "given"),
    [(SCOPE, ("memory.read",)), (f"{SCOPE} conversations:read", ())],
    ids=["without-memory.global", "without-memory:read"],
)
def test_the_switch_needs_the_entitlement_and_the_scope(store, scope, given) -> None:
    request_id = _ask(store, scope)
    with pytest.raises(la.MemoryGlobalNotGiven):
        store.decide(
            request_id, True, None, entitlements=list(given), memory_global=True, caller=OWNER
        )
    assert store.request(request_id)["status"] == "pending"


def test_an_app_may_ask_for_memory_global_but_not_quota_elevated(store) -> None:
    assert "memory.global" in la.ENTITLEMENTS
    assert "quota.elevated" not in la.ENTITLEMENTS
    kind, _view = store.authorize(
        {
            "response_type": "code",
            "client_id": kit.CLIENT,
            "client_name": "Notely",
            "redirect_uri": kit.REDIRECT,
            "scope": SCOPE,
            "entitlements": "memory.read quota.elevated",
            "state": "xyz",
            "code_challenge": kit.CHALLENGE,
            "code_challenge_method": "S256",
        }
    )
    assert kind != "created"


def test_a_revoked_grant_reads_its_switch_off(store, clock) -> None:
    # A paused grant is refused grant_paused before the handler reads the switch
    # (test_crew_api_grant_pause_auth covers every app route).
    revoked = _grant(store, clock)
    assert store.revoke_grant(revoked["grant_id"], caller=OWNER)
    assert store.memory_global(revoked["grant_id"]) is False


# ── the handler ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_an_app_with_the_switch_on_recalls_global_memory(store, clock, memory, app_store):
    _fact(memory, "user.editor", "The user prefers vim with a dark theme")
    _fact(memory, "user.lunch", "Soup on Mondays")
    tokens = _grant(store, clock)
    status, body = await _recall(_as_app(_request({"query": "vim editor"}), store, tokens))
    assert status == 200, body
    _valid(body)
    (row,) = body["results"]
    assert set(row) == {"text", "source", "score"}
    assert "vim" in row["text"] and row["source"] == "fact" and row["score"] > 0
    # Only Global memory was opened, never a Bot's store.
    assert memory.opened == [cm.GLOBAL_STORE] == [""]


@pytest.mark.asyncio
async def test_the_switch_off_is_insufficient_scope_and_nothing_is_read(
    store, clock, memory, app_store
) -> None:
    _fact(memory, "user.editor", "The user prefers vim")
    tokens = _grant(store, clock, switch=False)
    status, body = await _recall(_as_app(_request({"query": "vim"}), store, tokens))
    assert (status, body["error"]["code"]) == (403, "insufficient_scope")
    assert memory.opened == []
    (call,) = memory.audit.log_api_access.call_args_list
    assert (call.kwargs["outcome"], call.kwargs["error"]) == ("denied", "insufficient_scope")


@pytest.mark.asyncio
async def test_a_switch_that_cannot_be_read_is_off(store, clock, memory, monkeypatch) -> None:
    tokens = _grant(store, clock)

    def _broken():
        raise OSError("record gone")

    monkeypatch.setattr(la, "gateway_local_authorization", _broken)
    status, body = await _recall(_as_app(_request({"query": "vim"}), store, tokens))
    assert (status, body["error"]["code"]) == (403, "insufficient_scope")
    assert memory.opened == []


@pytest.mark.asyncio
async def test_an_entitlement_without_the_scope_is_insufficient_scope(
    store, clock, memory, app_store
) -> None:
    tokens = _grant(store, clock)
    credential = store.verify(tokens["access_token"])
    assert credential is not None
    request = _as_app(_request({"query": "x"}), store, tokens)
    request[CREDENTIAL_KEY] = SimpleNamespace(
        grant_id=credential.grant_id,
        scopes=frozenset({"conversations:read"}),
        entitlements=credential.entitlements,
    )
    status, body = await _recall(request)
    assert (status, body["error"]["code"]) == (403, "insufficient_scope")
    assert memory.opened == []


@pytest.mark.asyncio
async def test_a_teammate_is_refused_global_memory(memory) -> None:
    status, body = await _recall(_request({"query": "vim"}, user="U_TEAMMATE"))
    assert status == 403, body
    assert memory.opened == []


@pytest.mark.asyncio
async def test_the_owner_recalls_facts_and_episodes_best_first(memory) -> None:
    _fact(memory, "user.editor", "The user prefers vim with a dark theme")
    _episode(memory, "We set up vim plugins for the release work")
    status, body = await _recall(_request({"query": "vim"}))
    assert status == 200, body
    _valid(body)
    assert {row["source"] for row in body["results"]} == {"fact", "episode"}
    scores = [row["score"] for row in body["results"]]
    assert scores == sorted(scores, reverse=True)
    status, body = await _recall(_request({"query": "zeppelin"}))
    assert (status, body) == (200, {"results": []})


def _last_accessed(memory) -> dict[str, Any]:
    tier = memory.tier
    with tier._db_lock:
        return dict(tier.db.execute(f"SELECT id, last_accessed_at FROM {tier._epi_rel}").fetchall())


@pytest.mark.asyncio
async def test_a_recall_stamps_no_episode_as_used(memory) -> None:
    _episode(memory, "We set up vim plugins for the release work")
    # A query vector: the vector search is the one that stamps what it returns.
    memory.tier.embed_fn = lambda text: [1.0, 0.0]
    before = _last_accessed(memory)
    assert len(before) == 1
    status, body = await _recall(_request({"query": "vim"}))
    assert status == 200 and [row["source"] for row in body["results"]] == ["episode"]
    assert _last_accessed(memory) == before
    assert memory.tier._last_accessed_touch == {}
    # Control: the same recall outside the route stamps the episode it returned.
    memory.tier.recall("vim", cap=cm.RECALL_CAP)
    (stamped,) = _last_accessed(memory).values()
    assert stamped and stamped != next(iter(before.values()))


@pytest.mark.asyncio
async def test_limit_caps_the_rows(memory) -> None:
    for n in range(4):
        _fact(memory, f"project.release{n}", f"release step {n} for the vim build")
    status, body = await _recall(_request({"query": "release vim", "limit": 2}))
    assert status == 200 and len(body["results"]) == 2


@pytest.mark.asyncio
async def test_a_credential_is_redacted_the_source_names_no_chat_and_the_query_is_not_audited(
    memory,
) -> None:
    _fact(memory, "user.deploy", f"the deploy key is {SECRET} for the release", "dashboard:chat-9")
    status, body = await _recall(_request({"query": "deploy release"}))
    assert status == 200 and body["results"]
    text = json.dumps(body)
    # The fact's own label stays in its text; where it came from (a chat) does not.
    assert SECRET not in text and "[REDACTED" in text and "chat-9" not in text
    (call,) = memory.audit.log_api_access.call_args_list
    row = call.kwargs
    assert (row["operation"], row["outcome"]) == (cm.OPERATION, "allowed")
    assert "deploy" not in json.dumps(row)


@pytest.mark.asyncio
@pytest.mark.parametrize("separator", ["\x00", "\x01", "\b", "\f", "\x7f", "\u200b"])
async def test_a_fact_credential_split_by_an_invisible_character_is_redacted(
    memory, separator
) -> None:
    secret = github_classic(seed=54432)
    split = secret[:12] + separator + secret[12:]
    _fact(memory, "user.deploy", f"deploy key {split}")
    status, body = await _recall(_request({"query": "deploy"}))
    assert status == 200, body
    (row,) = body["results"]
    assert row["source"] == "fact"
    assert "[REDACTED" in row["text"]
    assert secret not in row["text"]
    assert split not in row["text"]
    assert json.dumps(split)[1:-1] not in row["text"]
    assert secret not in row["text"].replace(separator, "")
    _valid(body)


def _assert_no_hidden_credential(text: str, secret: str) -> None:
    """Check every escape layer, including the text an app can render invisibly."""
    for _ in range(64):
        visible = "".join(char for char in text if char.isprintable() and char != "\u200b")
        assert secret not in visible
        decoded = memory_v2.decode_json_escapes(text)
        if decoded == text:
            return
        text = decoded
    pytest.fail("response did not reach an escape fixed point")


@pytest.mark.asyncio
@pytest.mark.parametrize("separator", ["\x00", "\x01", "\x7f"])
@pytest.mark.parametrize("kind", ["fact", "episode"])
async def test_control_removal_cannot_create_a_credential_escape(monkeypatch, separator, kind):
    secret = github_classic(seed=54432)
    text = "deploy note: " + "\\" + separator + "u0067" + secret[1:]
    field, text_key = ("facts", "snippet") if kind == "fact" else ("episodes", "text")

    async def recall(request, query):
        return {"retrieval": {field: [{text_key: text}]}}

    monkeypatch.setattr(cm, "_recall", recall)
    monkeypatch.setattr(cm, "sel", lambda: Mock(spec=["log_api_access"]))
    status, body = await _recall(_request({"query": "deploy"}))
    assert status == 200, body
    (row,) = body["results"]
    assert row["source"] == kind
    _assert_no_hidden_credential(row["text"], secret)
    assert row["text"] == "[REDACTED: withheld memory]"
    _valid(body)


@pytest.mark.parametrize(
    "text",
    [
        "vim 中文 😀\u200b\u200c\u200d\ufeff",
        "docs https://example.com/guide?q=vim#settings",
        "vim\tsettings\nnext\rline",
        r"C:\build\run.bat \bword\b \f",
    ],
)
def test_certification_preserves_clean_text_exactly(text):
    assert cm._redact_memory_field(text) == text
    assert cm._certified_memory_text(text) == text


def _encoded_value(shape: str, text: str, depth: int) -> object:
    value: Any = {
        "value": {"value": text},
        "key": {text: "value"},
        "list": [text],
        "string": text,
        "prose": "note: " + json.dumps({"value": text}),
    }[shape]
    for _ in range(depth):
        value = {"payload": json.dumps(value)}
    return value


@pytest.mark.asyncio
async def test_nested_json_fact_credential_is_not_returned(memory) -> None:
    secret = github_classic(seed=54432)
    split = secret[:12] + "\x00" + secret[12:]
    _fact(memory, "user.deploy", {"payload": json.dumps({"value": split})})
    status, body = await _recall(_request({"query": "deploy"}))
    assert status == 200, body
    (row,) = body["results"]
    _assert_no_hidden_credential(row["text"], secret)
    assert "[REDACTED" in row["text"]


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", ["value", "key", "list", "string", "prose"])
@pytest.mark.parametrize("depth", range(4))
@pytest.mark.parametrize("separator", ["\x00", "\x01", "\x7f", "\u200b"])
@pytest.mark.parametrize(
    "secret,prefix",
    [
        (github_classic(seed=54432), ""),
        ("npm_" + synth(36, seed=7), "\\"),
        ("rk_live_" + synth(24, seed=8), "\\"),
    ],
    ids=["github", "fake-npm", "fake-stripe"],
)
async def test_fact_encoding_grid(memory, shape, depth, separator, secret, prefix) -> None:
    split = prefix + secret[:12] + separator + secret[12:]
    _fact(memory, "user.deploy", _encoded_value(shape, split, depth))
    status, body = await _recall(_request({"query": "deploy"}))
    assert status == 200, body
    (row,) = body["results"]
    _assert_no_hidden_credential(row["text"], secret)
    assert "[REDACTED" in row["text"]
    _valid(body)

    # `\b` and `\f` decode to control characters the redactor drops; still benign.
    benign = _encoded_value(
        shape, 'vim "settings" C:\\new\\theme C:\\build\\run.bat \\bword\\b \\f 中文', depth
    )
    _fact(memory, "user.benign", benign)
    status, body = await _recall(_request({"query": "benign"}))
    assert status == 200, body
    (row,) = body["results"]
    assert row["text"] == f"user.benign: {memory_v2.visible_json(json.dumps(benign))}"


@pytest.mark.asyncio
@pytest.mark.parametrize("depth", range(4))
@pytest.mark.parametrize("separator", ["\x00", "\x01", "\x7f", "\u200b"])
@pytest.mark.parametrize(
    "secret,prefix",
    [
        (github_classic(seed=54432), ""),
        ("npm_" + synth(36, seed=7), "\\"),
        ("rk_live_" + synth(24, seed=8), "\\"),
    ],
    ids=["github", "fake-npm", "fake-stripe"],
)
async def test_episode_encoding_grid(memory, depth, separator, secret, prefix) -> None:
    split = prefix + secret[:12] + separator + secret[12:]
    payload = _encoded_value("value", split, depth)
    _episode(memory, "deploy note: " + json.dumps(payload))
    status, body = await _recall(_request({"query": "deploy"}))
    assert status == 200, body
    (row,) = body["results"]
    _assert_no_hidden_credential(row["text"], secret)
    assert "[REDACTED" in row["text"]
    _valid(body)

    benign = "benign note: " + json.dumps(
        _encoded_value("value", r"C:\new\theme C:\build\run.bat \bword\b \f", depth)
    )
    _episode(memory, benign)
    status, body = await _recall(_request({"query": "benign"}))
    assert status == 200, body
    (row,) = body["results"]
    assert row["text"] == benign


@pytest.mark.asyncio
async def test_fact_and_episode_escapes_are_preserved(memory) -> None:
    text = 'vim "settings"\nC:\\new\\theme 😀'
    _fact(memory, "user.editor", text)
    _episode(memory, text)
    status, body = await _recall(_request({"query": "vim"}))
    assert status == 200, body
    found = {row["source"]: row["text"] for row in body["results"]}
    assert found == {
        "fact": f"user.editor: {memory_v2.visible_json(json.dumps(text))}",
        "episode": text,
    }
    _valid(body)


@pytest.mark.asyncio
async def test_a_benign_fact_label_with_colon_and_quotes_is_preserved(memory) -> None:
    assert (
        memory.tier.set_semantic(
            "user.benign",
            {"payload": json.dumps({"editor": "vim"})},
            1,
            "dashboard:chat-1",
            metadata={"subject": 'benign: "label"', "predicate": "uses", "scope": "global"},
        )
        is None
    )
    status, body = await _recall(_request({"query": "benign"}))
    assert status == 200, body
    (row,) = body["results"]
    assert row["text"] == (
        'user.benign (benign: "label", uses, global): '
        + memory_v2.visible_json(json.dumps({"payload": json.dumps({"editor": "vim"})}))
    )


def test_certification_checks_every_layer_before_returning_the_text(monkeypatch):
    redactor = Mock(side_effect=["original", "middle", "final"])
    decoder = Mock(side_effect=["middle", "final", "final"])
    monkeypatch.setattr(cm, "_redact_memory_field", redactor)
    monkeypatch.setattr(memory_v2, "decode_json_escapes", decoder)
    assert cm._certified_memory_text("original") == "original"
    assert [call.args for call in redactor.call_args_list] == [
        ("original",),
        ("middle",),
        ("final",),
    ]
    assert [call.args for call in decoder.call_args_list] == [
        ("original",),
        ("middle",),
        ("final",),
    ]


def test_certification_withholds_a_row_when_decoding_does_not_converge(monkeypatch):
    decoder = Mock(side_effect=lambda text: text + "x")
    monkeypatch.setattr(memory_v2, "decode_json_escapes", decoder)
    assert cm._certified_memory_text("benign") == "[REDACTED: withheld memory]"
    assert decoder.call_count == 64


@pytest.mark.asyncio
@pytest.mark.parametrize("failing", ["redactor", "decoder"])
async def test_certification_errors_return_503_without_memory_text(memory, monkeypatch, failing):
    _fact(memory, "user.deploy", "deploy notes")
    broken = Mock(side_effect=RuntimeError(SECRET))
    if failing == "redactor":
        monkeypatch.setattr(cm, "_redact_memory_field", broken)
    else:
        monkeypatch.setattr(cm, "memory_v2", SimpleNamespace(decode_json_escapes=broken))
    logged = Mock()
    monkeypatch.setattr(cm.logger, "warning", logged)
    status, body = await _recall(_request({"query": "deploy"}))
    assert (status, body["error"]["code"]) == (503, "instance_unavailable")
    assert SECRET not in json.dumps(body)
    assert SECRET not in str(logged.call_args_list)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("episode_size", "cut_kinds"), [(1000, {"fact"}), (1300, {"fact", "episode"})]
)
async def test_payload_halving_withholds_the_cut_rows_without_redacting_them(
    memory, monkeypatch, episode_size, cut_kinds
) -> None:
    from kiro_crew import memory_recall

    _fact(memory, "user.vim", "vim " + "😀" * 1000)
    _episode(memory, "vim " + "😀" * episode_size)
    bound = memory_recall.bound_recall_payload
    cuts = set()

    def capture(payload, **kwargs):
        for kind, field, text_key in (
            ("fact", "facts", "snippet"),
            ("episode", "episodes", "text"),
        ):
            assert not any(row.get(f"{text_key}_truncated") for row in payload["retrieval"][field])
        result = bound(payload, **kwargs)
        for kind, field, text_key in (
            ("fact", "facts", "snippet"),
            ("episode", "episodes", "text"),
        ):
            if any(row.get(f"{text_key}_truncated") for row in result["retrieval"][field]):
                cuts.add(kind)
        return result

    monkeypatch.setattr(memory_recall, "bound_recall_payload", capture)
    redactor = Mock(wraps=cm._redact_memory_field)
    certify = Mock(wraps=cm._certified_memory_text)
    decoder = Mock(wraps=memory_v2.decode_json_escapes)
    monkeypatch.setattr(cm, "_redact_memory_field", redactor)
    monkeypatch.setattr(cm, "_certified_memory_text", certify)
    monkeypatch.setattr(cm, "memory_v2", SimpleNamespace(decode_json_escapes=decoder))
    before = _last_accessed(memory)
    status, body = await _recall(_request({"query": "vim"}))
    assert status == 200, body
    assert cuts == cut_kinds
    assert {row["source"] for row in body["results"]} == {"fact", "episode"}
    for row in body["results"]:
        assert (row["text"] == "[REDACTED: truncated memory]") == (row["source"] in cuts)
    # Only intact rows reach the redactor; cut rows are withheld first.
    assert certify.call_count == 2 - len(cuts)
    assert redactor.call_count == 2 - len(cuts)
    assert decoder.call_count == 2 - len(cuts)
    for call in redactor.call_args_list:
        assert "😀" * 1000 in call.args[0]
    assert _last_accessed(memory) == before
    assert memory.opened == [cm.GLOBAL_STORE]


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "cap"), [("fact", 3000), ("episode", 3000), ("episode", 1400)])
async def test_credentials_straddling_a_recall_cut_are_withheld(memory, monkeypatch, kind, cap):
    from kiro_crew import memory_usage

    password = "boundarysecret"
    text = "vim " + "x" * 1000 + " https://reader:" + password + "x" * 800 + "@example.com"
    if kind == "fact":
        _fact(memory, "user.vim", text)
    else:
        _episode(memory, text)
    monkeypatch.setattr(cm, "RECALL_CAP", cap)
    with memory_usage.untracked():
        evidence = memory.tier.recall("vim", cap=cap)["retrieval"]
    (cut,) = evidence["facts" if kind == "fact" else "episodes"]
    field = "snippet" if kind == "fact" else "text"
    assert cut[f"{field}_truncated"] is True
    assert password in cut[field] and "@example.com" not in cut[field]
    redactor = Mock(wraps=cm._redact_memory_field)
    certify = Mock(wraps=cm._certified_memory_text)
    decoder = Mock(wraps=memory_v2.decode_json_escapes)
    monkeypatch.setattr(cm, "_redact_memory_field", redactor)
    monkeypatch.setattr(cm, "_certified_memory_text", certify)
    monkeypatch.setattr(cm, "memory_v2", SimpleNamespace(decode_json_escapes=decoder))
    before = _last_accessed(memory)
    status, body = await _recall(_request({"query": "vim", "limit": 1}))
    assert status == 200, body
    (row,) = body["results"]
    assert row["source"] == kind
    assert password not in row["text"]
    assert "[REDACTED" in row["text"]
    redactor.assert_not_called()
    certify.assert_not_called()
    decoder.assert_not_called()
    assert _last_accessed(memory) == before
    assert memory.tier._last_accessed_touch == {}


def test_rows_take_only_facts_and_episodes_and_never_a_lesson() -> None:
    result = {
        "lessons_context": "[lesson] never push to main",
        "semantic_context": "user.editor: vim",
        "retrieval": {
            "facts": [
                {"snippet": "user.editor: vim", "source": "user", "retrieval": {"score": 0.2}}
            ],
            "episodes": [{"text": "we used vim", "retrieval": {"cosine": 0.9}}, {"text": ""}],
        },
    }
    assert cm.rows(result, 5) == [
        {"text": "we used vim", "source": "episode", "score": 0.9},
        {"text": "user.editor: vim", "source": "fact", "score": 0.2},
    ]
    assert cm.rows({"retrieval": None}, 5) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        {},
        {"query": ""},
        {"query": "   "},
        {"query": 7},
        {"query": "x" * (cm.QUERY_MAX + 1)},
        {"query": "x", "limit": 0},
        {"query": "x", "limit": 11},
        {"query": "x", "limit": True},
        {"query": "x", "limit": "5"},
        {"query": "x", "store": "alice"},
        ["x"],
    ],
    ids=[
        "no-query",
        "empty",
        "blank",
        "not-text",
        "too-long",
        "limit-0",
        "limit-11",
        "limit-bool",
        "limit-text",
        "extra-field",
        "not-object",
    ],
)
async def test_a_body_the_contract_does_not_allow_is_400(memory, body) -> None:
    status, answer = await _recall(_request(body))
    assert (status, answer["error"]["code"]) == (400, "invalid_request")
    assert memory.opened == []


@pytest.mark.asyncio
async def test_a_body_that_is_not_json_is_400(memory) -> None:
    status, answer = await _recall(_request(raw=b"{not json"))
    assert (status, answer["error"]["code"]) == (400, "invalid_request")


@pytest.mark.asyncio
async def test_a_body_over_the_limit_is_413_and_one_without_a_length_is_400(memory) -> None:
    raw = json.dumps({"query": "x" * (cm.BODY_MAX + 1)}).encode()
    status, answer = await _recall(_request(raw=raw))
    assert (status, answer["error"]["code"]) == (413, "payload_too_large")
    status, answer = await _recall(_request({"query": "x"}, length=False))
    assert (status, answer["error"]["code"]) == (400, "invalid_request")


@pytest.mark.asyncio
async def test_memory_that_cannot_answer_is_503_and_names_no_query(memory, monkeypatch) -> None:
    async def _broken(state, name):
        raise OSError("disk gone: secret-query-text")

    monkeypatch.setattr(cm, "vector_memory_for_store", _broken)
    with pytest.MonkeyPatch.context() as patch:
        logged = Mock()
        patch.setattr(cm.logger, "warning", logged)
        status, answer = await _recall(_request({"query": "secret-query-text"}))
    assert (status, answer["error"]["code"]) == (503, "instance_unavailable")
    assert "secret-query-text" not in json.dumps([c.args for c in logged.call_args_list])


@pytest.mark.asyncio
async def test_the_spec_says_what_is_served_and_what_is_not(memory) -> None:
    operation = _PATHS[cm.PATH]["post"]
    assert operation["x-crew-status"] == "available"
    assert operation["x-crew-available-to"] == ["owner", "app"]
    assert operation["x-crew-stability"] == "preview"
    assert operation["x-crew-entitlement"] == list(BOTH)
    mark = operation["x-crew-not-served-yet"]
    assert mark["request-headers"] == ["Idempotency-Key"]
    response = await cm.api_memory_recall(_request({"query": "x"}))
    declared = set(operation["responses"]["200"]["headers"])
    sent = {name for name in declared if name in response.headers}
    assert response.status == 200 and declared - sent == set(mark["response-headers"])
    request = _COMPONENTS["schemas"]["RecallRequest"]["properties"]
    assert (request["query"]["maxLength"], request["limit"]["maximum"]) == (
        cm.QUERY_MAX,
        cm.LIMIT_MAX,
    )


@pytest.mark.asyncio
async def test_a_switch_turned_off_during_the_recall_answers_none_of_it(
    store, clock, memory, app_store, monkeypatch
) -> None:
    _fact(memory, "user.editor", "The user prefers vim")
    tokens = _grant(store, clock)
    recall = cm._recall

    async def _recall_then_off(request: Any, query: str) -> Any:
        found = await recall(request, query)
        monkeypatch.setattr(store, "memory_global", lambda _grant_id: False)
        return found

    monkeypatch.setattr(cm, "_recall", _recall_then_off)
    status, body = await _recall(_as_app(_request({"query": "vim"}), store, tokens))
    assert memory.opened  # it was searched
    assert (status, body["error"]["code"]) == (403, "insufficient_scope")
    assert "vim" not in json.dumps(body)
    told = [call.kwargs["outcome"] for call in memory.audit.log_api_access.call_args_list]
    assert told == ["denied"]


@pytest.mark.asyncio
@pytest.mark.parametrize("off", [True, False])
@pytest.mark.parametrize(
    "asked, kept",
    [({"query": "vim"}, 503), ({"query": ""}, 400), ({"query": "x" * cm.BODY_MAX}, 413)],
    ids=["search", "bad", "large"],
)
async def test_a_failed_recall_with_the_switch_turned_off_says_only_that(
    store, clock, memory, app_store, monkeypatch, asked, kept, off
) -> None:
    tokens = _grant(store, clock)
    request = _as_app(_request(asked), store, tokens)
    switch, reads = store.memory_global, []

    def _on_at_first(grant_id: str) -> bool:
        reads.append(grant_id)
        return switch(grant_id) and not (off and len(reads) > 1)

    async def _broken(_request: Any, _query: str) -> Any:
        raise OSError("private detail")

    monkeypatch.setattr(store, "memory_global", _on_at_first)
    monkeypatch.setattr(cm, "_recall", _broken)
    status, body = await _recall(request)
    if off:
        assert (status, body["error"]["code"]) == (403, "insufficient_scope")
    else:
        assert status == kept

"""A failed conformance read row names why its call failed, not only the error's code.

The read rows (``health``, ``context``, ``search``, ``list``, ``list pages to the end``,
``list status=all`` and ``get``) are what the terminal kit
(``python -m kiro_crew.memory_provider.conformance``) and the owner's route print. A
failed one carries the error's message exactly as the ``connect`` row does: the deadline
a ``context`` ran past, the field the contract refused in an answer, or the provider's
own reason. Through the route, a provider's message that is a JSON document comes back
scrubbed the same way on both. An error with no message of its own reads as its code, a
row that passes keeps its own detail, and which rows pass or fail is the same as with
the code alone.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from member_memory_helpers import make_request
from memory_provider_helpers import fixture_provider

from kiro_crew.dashboard.handlers import memory_provider as handlers
from kiro_crew.memory_provider import conformance
from kiro_crew.memory_provider.contract import (
    MAX_META_VALUE,
    MAX_REASON,
    BlockingProvider,
    Capabilities,
    Health,
    MemoryItem,
    Page,
    ProviderInvalidResponse,
    ProviderNotSupported,
    ProviderUnavailable,
    error_from_wire,
)
from kiro_crew.testing.synthetic_credentials import github_classic

pytestmark = pytest.mark.xdist_group("memory_provider")


def _rows(report: dict) -> dict[str, dict]:
    return {row["name"]: row for row in report["checks"]}


def _failed(rows: dict[str, dict]) -> set[str]:
    return {name for name, row in rows.items() if not row["ok"]}


def test_a_timestamp_in_milliseconds_names_the_field_on_each_row_it_fails(
    monkeypatch, tmp_path
) -> None:
    # Over the fixture app's real wire: the one item in its conformance store has
    # created_at in milliseconds, which the contract refuses in every answer carrying it.
    text = "conformance fixture: uses zsh."
    item = {"id": "m1", "kind": "fact", "text": text, "created_at": 1_700_000_000_000}
    data = tmp_path / "provider.json"
    store = {"stores": {"conformance": {"m1": item}}, "keys": {}, "next": 2, "calls": []}
    data.write_text(json.dumps(store), encoding="utf-8")
    with fixture_provider(monkeypatch, data) as served:
        rows = _rows(asyncio.run(conformance.run(served.fixture)))
    failed = _failed(rows)
    assert failed == {"context", "search", "list", "list pages to the end", "list status=all"}
    for name in failed:
        assert rows[name]["detail"] == "created_at must be Unix time in seconds"
    assert not any(text in row["detail"] for row in rows.values())


def test_a_meta_key_whose_value_is_too_long_never_shows_in_a_row(monkeypatch, tmp_path) -> None:
    # Over the fixture app's real wire: the stored item's meta key holds a token and its
    # value runs past MAX_META_VALUE. The rows name the cap, never the provider's key.
    token = github_classic()
    item = {"id": "m1", "kind": "fact", "text": "a fact", "created_at": 1_700_000_000}
    item["meta"] = {token: "v" * (MAX_META_VALUE + 1)}
    data = tmp_path / "provider.json"
    store = {"stores": {"conformance": {"m1": item}}, "keys": {}, "next": 2, "calls": []}
    data.write_text(json.dumps(store), encoding="utf-8")
    with fixture_provider(monkeypatch, data) as served:
        rows = _rows(asyncio.run(conformance.run(served.fixture)))
    assert "context" in _failed(rows)
    assert rows["context"]["detail"] == f"a meta value is longer than {MAX_META_VALUE} characters"
    assert not any(token in row["detail"] for row in rows.values())


class _Stub(BlockingProvider):
    """Serves every read op and keeps retired items; *fails* names the op that raises."""

    provider_id = "stub"

    def __init__(self, fails: str, error: Exception, ops: frozenset[str] | None = None) -> None:
        self.fails, self.error = fails, error
        self.ops = frozenset({"context", "search", "get", "list"}) if ops is None else ops

    def capabilities(self) -> Capabilities:
        self._maybe("connect")
        return Capabilities(
            1, "stub", "1", "local", True, self.ops, frozenset({"fact"}), retired=True
        )  # fmt: skip

    def _maybe(self, op: str) -> None:
        if op == self.fails:
            raise self.error

    def blocking_health(self) -> Health:
        self._maybe("health")
        return Health(True)

    def blocking_context(self, scope, query, budget_chars):
        self._maybe("context")
        return []

    def blocking_search(self, scope, query, limit, kinds):
        self._maybe("search")
        return []

    def blocking_list(self, scope, cursor, kinds, status, updated_after=None):
        self._maybe("list" if status != "all" else "list_all")
        return Page((MemoryItem("m1", "fact", "a fact"),))

    def blocking_get(self, scope, item_id):
        self._maybe("get")
        return MemoryItem(item_id, "fact", "a fact")


@pytest.mark.parametrize(
    ("op", "rows"),
    [
        ("health", {"health"}),
        ("context", {"context"}),
        ("search", {"search"}),
        ("list", {"list", "list pages to the end"}),
        ("list_all", {"list status=all"}),
        ("get", {"get"}),
    ],
)
def test_each_failed_read_row_names_the_message(op: str, rows: set[str]) -> None:
    error = ProviderInvalidResponse("item kind is not one of the contract kinds")
    got = _rows(asyncio.run(conformance.run(_Stub(op, error))))
    assert _failed(got) == rows
    for name in rows:
        assert got[name]["detail"] == "item kind is not one of the contract kinds"


def test_a_context_past_its_deadline_says_it_timed_out_under_a_passing_health() -> None:
    # The wire client's own words when context runs past its deadline.
    error = ProviderUnavailable("context timed out after 3s")
    rows = _rows(asyncio.run(conformance.run(_Stub("context", error))))
    assert _failed(rows) == {"context"}
    assert rows["context"]["detail"] == "context timed out after 3s"


def test_a_provider_s_own_refusal_reads_as_its_message() -> None:
    error = error_from_wire({"code": "refused", "message": "the store is over its quota"})
    rows = _rows(asyncio.run(conformance.run(_Stub("search", error))))
    assert rows["search"] == {**rows["search"], "ok": False}
    assert rows["search"]["detail"] == "the store is over its quota"


@pytest.mark.asyncio
async def test_a_json_message_comes_back_from_the_route_scrubbed_as_the_connect_row_is(
    monkeypatch,
) -> None:
    token = github_classic()
    # The credential is split by a control character the JSON text spells \u0001, so
    # only the redaction's scan of the decoded document sees it whole.
    message = json.dumps({"detail": "the key was refused", "seen": f"{token[:4]}\x01{token[4:]}"})

    async def report(provider: _Stub) -> dict[str, dict]:
        monkeypatch.setattr(handlers, "_provider_by_id", lambda _pid: provider)
        response = await handlers.api_memory_provider_conformance(
            make_request(
                SimpleNamespace(),
                "/api/memory/provider/conformance",
                body={"provider": "app:stub/stub"},
                internal=True,
            )
        )
        assert response.status == 200
        return _rows(json.loads(response.body))

    error = error_from_wire({"code": "refused", "message": message})
    connect = (await report(_Stub("connect", error)))["connect"]
    context = (await report(_Stub("context", error)))["context"]
    assert connect["ok"] is False and context["ok"] is False
    assert context["detail"] == connect["detail"] != message
    assert token[4:] not in context["detail"]


@pytest.mark.parametrize("op", ["connect", "context"])
@pytest.mark.parametrize("extra", [1, 400])
def test_a_message_cut_to_max_reason_reads_as_its_code(op: str, extra: int) -> None:
    # A cut JSON document does not decode, so the route could only scan it as text. The
    # row keeps the code and says the provider's message was withheld.
    message = json.dumps({"detail": "x" * (MAX_REASON + extra)})
    error = error_from_wire({"code": "refused", "message": message})
    rows = _rows(asyncio.run(conformance.run(_Stub(op, error))))
    withheld = f"refused (the provider's message ran past {MAX_REASON} characters and is not shown)"
    assert rows[op] == {**rows[op], "ok": False, "detail": withheld}


def test_a_message_exactly_max_reason_long_is_kept_whole() -> None:
    message = "y" * MAX_REASON
    error = error_from_wire({"code": "refused", "message": message})
    rows = _rows(asyncio.run(conformance.run(_Stub("context", error))))
    assert rows["context"]["detail"] == message


@pytest.mark.parametrize(
    "error",
    [ProviderUnavailable(), error_from_wire({"code": "unavailable", "message": ""})],
    ids=["raised-bare", "wire-empty-message"],
)
def test_an_error_with_no_message_of_its_own_reads_as_its_code(error) -> None:
    rows = _rows(asyncio.run(conformance.run(_Stub("context", error))))
    assert rows["context"] == {**rows["context"], "ok": False, "detail": "unavailable"}


def test_a_search_the_provider_does_not_serve_passes_with_its_code() -> None:
    stub = _Stub("search", ProviderNotSupported("search"), ops=frozenset({"context", "list"}))
    rows = _rows(asyncio.run(conformance.run(stub)))
    assert not _failed(rows)
    assert rows["search"] == {**rows["search"], "ok": True, "detail": "not_supported"}

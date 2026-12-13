"""The conformance kit's write checks hold a provider to what they promise.

A provider the kit passes can be switched in to replace Crew's memory, where a
``learn_remove`` counts a ``deleted`` answer as removed. So the ``delete`` check reads
the probe back: a delete that answers ``deleted`` while the item stays active fails it,
and a delete that removes the item or leaves it ``retired`` or ``draft`` passes. A
provider that does not serve ``get`` is judged on its answer, and a delete or read-back
that fails, with a provider error or any other exception, fails its row without keeping
the next probe from being deleted.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import replace
from types import SimpleNamespace

import pytest

from kiro_crew.memory_provider import conformance
from kiro_crew.memory_provider.contract import (
    BlockingProvider,
    Capabilities,
    Health,
    MemoryItem,
    Page,
    ProviderError,
    ProviderInvalidResponse,
    ProviderNotSupported,
    ProviderRefused,
    ProviderUnavailable,
    WriteResult,
)

CAPS = Capabilities(
    api_version=1,
    provider_name="probe",
    provider_version="1",
    egress="local",
    read_only=False,
    ops=frozenset(("context", "search", "get", "list", "put", "delete")),
    kinds=frozenset(("note", "fact")),
    verbatim=True,
    preserves_timestamps=True,
    keeps_origin=True,
    idempotent=True,
)


class _Probe(BlockingProvider):
    """Keeps what it is sent; *on_delete* says what a delete does before it answers ``deleted``.

    ``remove`` drops the item, ``retired`` and ``draft`` set that status, and ``keep``
    leaves it as it was.
    """

    provider_id = "probe"

    def __init__(self, *, on_delete: str = "remove") -> None:
        self.items: dict[str, MemoryItem] = {}
        self.keys: dict[str, WriteResult] = {}
        self.on_delete = on_delete

    def capabilities(self) -> Capabilities:
        return CAPS

    def blocking_health(self) -> Health:
        return Health(True)

    def live(self) -> list[MemoryItem]:
        return [i for i in self.items.values() if i.status == "active"]

    def blocking_context(self, scope, query, budget_chars):
        return self.live()

    def blocking_search(self, scope, query, limit, kinds):
        return self.live()[:limit]

    def blocking_list(self, scope, cursor, kinds, status, updated_after=None) -> Page:
        return Page(tuple(self.items.values() if status == "all" else self.live()))

    def blocking_get(self, scope, item_id):
        return self.items.get(item_id)

    def blocking_put(self, scope, item, idempotency_key, item_id=None, **_k) -> WriteResult:
        if idempotency_key in self.keys:
            return replace(self.keys[idempotency_key], replayed=True)
        new_id = f"m{len(self.keys) + 1}"
        self.items[new_id] = MemoryItem(
            id=new_id,
            kind=item.kind,
            text=item.text,
            created_at=item.created_at,
            updated_at=item.updated_at,
            origin=item.origin,
        )
        self.keys[idempotency_key] = WriteResult("inserted", id=new_id)
        return self.keys[idempotency_key]

    def blocking_delete(self, scope, item_id) -> WriteResult:
        if item_id not in self.items:
            return WriteResult("unchanged", id=item_id)
        if self.on_delete == "remove":
            del self.items[item_id]
        elif self.on_delete in ("retired", "draft"):
            self.items[item_id] = replace(self.items[item_id], status=self.on_delete)
        return WriteResult("deleted", id=item_id)


class _NoGet(_Probe):
    """Does not serve ``get``, and answers ``not_supported`` if it is asked anyway."""

    def capabilities(self) -> Capabilities:
        return replace(CAPS, ops=CAPS.ops - {"get"})

    def blocking_get(self, scope, item_id):
        raise ProviderNotSupported("get")


class _NotIdempotent(_Probe):
    """Ignores the idempotency key, so the replayed put stores a second probe."""

    def blocking_put(self, scope, item, idempotency_key, item_id=None, **_k) -> WriteResult:
        return super().blocking_put(scope, item, f"{idempotency_key}:{len(self.keys)}")


class _GetFailsOnceGone(_NotIdempotent):
    """Its ``get`` raises *error* for an id it does not hold."""

    def __init__(self, error: type[Exception]) -> None:
        super().__init__()
        self.error = error

    def blocking_get(self, scope, item_id):
        if item_id not in self.items:
            raise self.error(item_id)
        return super().blocking_get(scope, item_id)


class _DedupesByText(_Probe):
    """Answers a put whose text a live item already has with that item, ``unchanged``."""

    def blocking_put(self, scope, item, idempotency_key, item_id=None, **_k) -> WriteResult:
        for existing in self.live():
            if existing.text == item.text and idempotency_key not in self.keys:
                self.keys[idempotency_key] = WriteResult("unchanged", id=existing.id)
                return self.keys[idempotency_key]
        return super().blocking_put(scope, item, idempotency_key, item_id)


class _AnswersUnchanged(_Probe):
    """Answers every put ``unchanged``, as if the probe were already stored."""

    def blocking_put(self, scope, item, idempotency_key, item_id=None, **_k) -> WriteResult:
        if idempotency_key in self.keys:
            return replace(self.keys[idempotency_key], replayed=True)
        self.keys[idempotency_key] = WriteResult("unchanged")
        return self.keys[idempotency_key]


class _UnchangedThenLost(_AnswersUnchanged):
    """Answers its first put ``unchanged`` and fails its second, as if that answer were lost."""

    def __init__(self) -> None:
        super().__init__()
        self.puts = 0

    def blocking_put(self, scope, item, idempotency_key, item_id=None, **_k) -> WriteResult:
        self.puts += 1
        if self.puts == 2:
            raise ProviderUnavailable("timed out")
        return super().blocking_put(scope, item, idempotency_key, item_id)


class _KeepsShortTexts(_Probe):
    """Says it keeps texts of up to 40 characters, and refuses a longer put."""

    def capabilities(self) -> Capabilities:
        return replace(CAPS, max_text=40)

    def blocking_put(self, scope, item, idempotency_key, item_id=None, **_k) -> WriteResult:
        if len(item.text) > 40:
            raise ProviderRefused("text longer than max_text")
        return super().blocking_put(scope, item, idempotency_key, item_id)


class _GetAnswersAnother(_Probe):
    """Keeps a deleted probe, and answers ``get`` for it with another, retired item."""

    def __init__(self) -> None:
        super().__init__(on_delete="keep")
        self.deleted: set[str] = set()

    def blocking_delete(self, scope, item_id) -> WriteResult:
        self.deleted.add(item_id)
        return super().blocking_delete(scope, item_id)

    def blocking_get(self, scope, item_id):
        held = super().blocking_get(scope, item_id)
        if held is not None and item_id in self.deleted:
            return replace(held, id="other", status="retired")
        return held


class _AnswerLostAfterPut(_Probe):
    """Its put number *lost* stores the probe and then fails, as if the answer were lost."""

    def __init__(self, lost: int) -> None:
        super().__init__()
        self.lost = lost
        self.puts = 0

    def blocking_put(self, scope, item, idempotency_key, item_id=None, **_k) -> WriteResult:
        answer = super().blocking_put(scope, item, idempotency_key, item_id)
        self.puts += 1
        if self.puts == self.lost:
            raise ProviderUnavailable("timed out")
        return answer


class _PutRaises(_Probe):
    """Its first put raises *error*, and a resend of the same key raises *resend*."""

    def __init__(self, error: type[ProviderError], resend: type[Exception]) -> None:
        super().__init__()
        self.error = error
        self.resend = resend
        self.puts = 0

    def blocking_put(self, scope, item, idempotency_key, item_id=None, **_k) -> WriteResult:
        self.puts += 1
        raise (self.error if self.puts == 1 else self.resend)("down")


class _FirstDeleteRaises(_NotIdempotent):
    """Its delete of the first probe raises ``KeyError``."""

    def blocking_delete(self, scope, item_id) -> WriteResult:
        if item_id == "m1":
            raise KeyError(item_id)
        return super().blocking_delete(scope, item_id)


def _failed(report: dict) -> list[str]:
    return [c["name"] for c in report["checks"] if not c["ok"]]


def _row(report: dict, name: str) -> tuple[bool, str]:
    (row,) = [c for c in report["checks"] if c["name"] == name]
    return row["ok"], row["detail"]


def _pin_run_ids(monkeypatch, *runs: uuid.UUID) -> None:
    ids = iter(runs)
    # raising=False: on a kit without run ids the pin does nothing and the case still runs.
    monkeypatch.setattr(
        conformance, "uuid", SimpleNamespace(uuid4=lambda: next(ids)), raising=False
    )


@pytest.mark.parametrize("on_delete", ["remove", "retired", "draft"])
def test_a_delete_that_takes_the_probe_out_of_use_passes(on_delete: str) -> None:
    provider = _Probe(on_delete=on_delete)
    report = asyncio.run(conformance.run(provider, write=True))
    assert _failed(report) == [] and report["passed"] is True
    assert _row(report, "delete") == (True, "deleted")
    assert provider.live() == []


def test_a_provider_without_get_is_judged_on_its_delete_answer() -> None:
    provider = _NoGet()
    report = asyncio.run(conformance.run(provider, write=True))
    assert _failed(report) == [] and report["passed"] is True
    assert _row(report, "delete") == (True, "deleted")
    assert provider.items == {}


@pytest.mark.parametrize(
    ("error", "detail"),
    [(ProviderUnavailable, "read-back unavailable"), (KeyError, "read-back raised KeyError")],
)
def test_a_failed_read_back_fails_its_row_and_the_next_probe_is_still_deleted(
    error: type[Exception], detail: str
) -> None:
    provider = _GetFailsOnceGone(error)
    report = asyncio.run(conformance.run(provider, write=True))
    assert _failed(report) == ["put idempotent", "delete", "delete second copy"]
    assert _row(report, "delete") == (False, detail)
    assert _row(report, "delete second copy") == (False, detail)
    assert provider.items == {}


def test_a_delete_that_raises_fails_its_row_and_the_next_probe_is_still_deleted() -> None:
    provider = _FirstDeleteRaises()
    report = asyncio.run(conformance.run(provider, write=True))
    assert _failed(report) == ["put idempotent", "delete"]
    assert _row(report, "delete") == (False, "delete raised KeyError")
    assert _row(report, "delete second copy") == (True, "deleted")
    assert list(provider.items) == ["m1"]


def test_a_read_back_that_answers_another_item_fails_delete() -> None:
    provider = _GetAnswersAnother()
    report = asyncio.run(conformance.run(provider, write=True))
    assert _failed(report) == ["delete"]
    assert _row(report, "delete") == (False, "read-back answered another item, other")
    assert [i.id for i in provider.live()] == ["m1"]


def test_a_kept_probe_is_caught_again_on_the_next_run(monkeypatch) -> None:
    _pin_run_ids(monkeypatch, uuid.UUID(int=1), uuid.UUID(int=2))
    provider = _DedupesByText(on_delete="keep")
    first = asyncio.run(conformance.run(provider, write=True))
    second = asyncio.run(conformance.run(provider, write=True))
    assert _failed(first) == ["delete"] and _failed(second) == ["delete"]
    assert _row(second, "delete") == (False, "deleted, but the item still reads back active")
    assert len(provider.live()) == 2


def test_a_run_whose_put_stores_no_new_probe_fails_delete() -> None:
    report = asyncio.run(conformance.run(_AnswersUnchanged(), write=True))
    assert _failed(report) == ["delete"] and report["passed"] is False
    assert _row(report, "delete") == (
        False,
        "put answered with no new probe, so no delete was checked",
    )


@pytest.mark.parametrize("lost", [1, 2])
def test_a_put_whose_answer_is_lost_still_has_its_probe_deleted(lost: int) -> None:
    provider = _AnswerLostAfterPut(lost)
    report = asyncio.run(conformance.run(provider, write=True))
    assert _failed(report) == ["put"] and _row(report, "delete") == (True, "deleted")
    assert provider.puts == 2 and provider.items == {}


def test_a_second_put_whose_answer_is_lost_is_not_resent() -> None:
    provider = _UnchangedThenLost()
    report = asyncio.run(conformance.run(provider, write=True))
    assert "put" in _failed(report) and provider.puts == 2


def test_a_provider_with_a_short_max_text_takes_the_probe() -> None:
    provider = _KeepsShortTexts()
    report = asyncio.run(conformance.run(provider, write=True))
    assert _failed(report) == [] and report["passed"] is True
    assert provider.items == {}


@pytest.mark.parametrize(
    ("error", "resend", "puts"),
    [
        (ProviderUnavailable, ProviderUnavailable, 2),
        (ProviderUnavailable, KeyError, 2),
        (ProviderInvalidResponse, ProviderUnavailable, 2),
        (ProviderRefused, ProviderRefused, 1),
    ],
)
def test_a_put_that_raises_fails_its_own_row_and_adds_no_delete_row(
    error: type[ProviderError], resend: type[Exception], puts: int
) -> None:
    provider = _PutRaises(error, resend)
    report = asyncio.run(conformance.run(provider, write=True))
    assert _failed(report) == ["put"] and report["passed"] is False
    assert _row(report, "put") == (False, error.code) and provider.puts == puts


def test_a_delete_that_answers_deleted_and_keeps_the_probe_fails_the_kit() -> None:
    provider = _Probe(on_delete="keep")
    report = asyncio.run(conformance.run(provider, write=True))
    assert [i.status for i in provider.items.values()] == ["active"]
    assert _failed(report) == ["delete"] and report["passed"] is False
    assert _row(report, "delete") == (False, "deleted, but the item still reads back active")

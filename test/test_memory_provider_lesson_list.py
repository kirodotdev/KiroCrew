"""``GET /api/lessons`` from a provider that replaces Crew's memory answers as Crew's own list.

In ``replace`` mode the route is answered by ``memory_provider.lesson_routes.list_page``.
Crew's own branch reports each row's ``repo_scope`` as the ``DELETE /api/lessons``
selector that names that row (``cron_lessons._lesson_scope_selector``): ``""`` for a
global lesson, the canonical fragment for a scoped one, and ``None`` only for a stored
scope the delete cannot select. ``learn_list`` renders ``None`` as ``(scope: unusable)``,
and the Memory tab's Delete sends no selector for it, which removes the rule in every
scope. As in Crew's own stores, a selector never claims a row whose stored scope is
present but unusable, so the global row's selector names that row alone.

The page is the window Crew's own list answers: ``offset`` counts back from the newest
lesson and the rows read oldest first, so below the route's scan bound a lesson
``learn_add`` just saved is on the first page and ``learn_list``'s "N older not shown"
is true. The contract gives
``list`` no order, and the providers in the tree list in opposite orders (the fixture
app oldest first, Crew's own memory through the contract newest first).
"""

from __future__ import annotations

import json
from collections import Counter
from types import SimpleNamespace

import pytest
from member_memory_helpers import env  # noqa: F401 -- the fixture is requested by name
from member_memory_helpers import make_request
from memory_provider_helpers import FIXTURE_ID, fixture_provider, set_provider

from kiro_crew.dashboard.handlers import cron_lessons
from kiro_crew.memory_provider import lesson_routes, render
from kiro_crew.memory_provider.contract import (
    MemoryItem,
    NewItem,
    Page,
    ProviderScope,
    WriteResult,
)
from kiro_crew.memory_provider.resolver import MemoryRoute
from kiro_crew.testing.synthetic_credentials import github_classic

SESSION = "dashboard:alice"
STORE = "member-alice"  # the store ``env`` binds SESSION to
RULE = "Prefer tabs over spaces."
PAGE = 50
BASE = 1_765_000_000.0
COUNT = 60


class _Provider:
    """Lists the items it holds, a page at a time, in the order it was given them."""

    def __init__(self, items: list[MemoryItem]) -> None:
        self.items = items
        self.written: list[str | None] = []
        self.deleted: list[str] = []

    async def list(self, scope, cursor, kinds, status, updated_after=None) -> Page:
        start = int(cursor or 0)
        more = start + PAGE < len(self.items)
        return Page(tuple(self.items[start : start + PAGE]), str(start + PAGE) if more else None)

    async def put(self, scope, item, key, item_id=None, *, expected_revision=None) -> WriteResult:
        self.written.append(item_id)
        return WriteResult("updated", item_id)

    async def delete(self, scope, item_id: str) -> WriteResult:
        self.deleted.append(item_id)
        return WriteResult("deleted", item_id)


def _route(monkeypatch, provider: _Provider) -> MemoryRoute:
    async def scope(route, store, session_key):
        return ProviderScope("default", None, "persistent", "dashboard")

    monkeypatch.setattr(lesson_routes, "_scope", scope)
    return MemoryRoute("replace", "app:fake/fake", provider=provider)


async def _page(monkeypatch, items: list[MemoryItem], **window: int) -> dict:
    route = _route(monkeypatch, _Provider(items))
    response = await lesson_routes.list_page(
        route, store="", session_key="dashboard:ui", **{"limit": PAGE, "offset": 0, **window}
    )
    return json.loads(response.text)


@pytest.fixture
def served(monkeypatch, tmp_path, env):  # noqa: F811 -- the imported fixture
    env.state.push_refresh = lambda *_a: None
    env.state._background_tasks = set()
    with fixture_provider(monkeypatch, tmp_path / "provider.json") as fixture:
        fixture.env = env
        yield fixture


def _call(served, body: dict | None = None, method: str | None = None):
    return make_request(
        served.env.state, "/api/lessons", method=method, body=body, internal=True, session=SESSION
    )


async def _listed(served) -> dict:
    return json.loads((await cron_lessons.api_lessons(_call(served))).text)


@pytest.mark.xdist_group("memory_provider")
@pytest.mark.asyncio
async def test_a_global_lesson_lists_as_global_and_its_delete_leaves_every_other_copy(
    served, monkeypatch
) -> None:
    from kiro_crew import mcp_core
    from kiro_crew.mcp_tools import learn

    set_provider("replace", FIXTURE_ID)
    for body in ({"rule": RULE}, {"rule": RULE, "repo_scope": "src/pkg"}):
        created = json.loads((await cron_lessons.api_lessons_create(_call(served, body))).text)
        assert created["ok"] is True, created
    # Copies held under stored scopes Crew never writes, as an app's import can hold
    # them: a blank fragment and an all-slash one, both withheld from every turn.
    scope = render.scope_for(STORE, session_key=SESSION)
    for stored in ("repo:", "repo:/"):
        served.fixture.blocking_put(scope, NewItem("rule", RULE, scopes=(stored,)), stored)

    listed = await _listed(served)
    rows = Counter((row["rule"], row["repo_scope"]) for row in listed["lessons"])
    assert rows == Counter({(RULE, ""): 1, (RULE, "src/pkg"): 1, (RULE, None): 2})
    assert listed["total"] == sum(rows.values())
    monkeypatch.setattr(mcp_core, "_get", lambda path, *a, **k: listed)
    assert sorted(learn.learn_list("learn_list", {}).splitlines()) == [
        f"[knowledge] {RULE}",
        f"[knowledge] {RULE} (scope: src/pkg)",
        f"[knowledge] {RULE} (scope: unusable)",
        f"[knowledge] {RULE} (scope: unusable)",
    ]

    # The Memory tab's Delete of the global row: the row's selector goes with it only
    # when it is a string (``deleteLesson`` in website/src/api/client.ts).
    global_id = next(item["id"] for item in served.items(STORE) if not item.get("scopes"))
    row = next(row for row in listed["lessons"] if row["id"] == global_id)
    delete = {"rule": row["rule"], "exact": True}
    if isinstance(row["repo_scope"], str):
        delete["repo_scope"] = row["repo_scope"]
    removed = await cron_lessons.api_lessons_delete(_call(served, delete, "DELETE"))
    assert json.loads(removed.text)["ok"] is True
    left = (await _listed(served))["lessons"]
    assert Counter((row["rule"], row["repo_scope"]) for row in left) == rows - Counter(
        {(RULE, ""): 1}
    )


@pytest.mark.asyncio
async def test_each_stored_scope_lists_the_selector_crews_own_list_reports(monkeypatch) -> None:
    selectors = {
        (): "",
        ("repo:src/pkg",): "src/pkg",
        ("repo:src/pkg/",): "src/pkg",
        # A stored scope the delete route refuses as a selector stays unusable: a blank
        # fragment is scoped-but-broken, as the injection gate reads it, not global.
        ("repo:",): None,
        ("repo:/",): None,
        # A credential-shaped fragment is withheld rather than echoed for a selector.
        (f"repo:src/{github_classic()}",): None,
    }
    items = [
        MemoryItem(id=f"id-{n}", kind="rule", text=f"Rule {n}.", scopes=scopes)
        for n, scopes in enumerate(selectors)
    ]
    body = await _page(monkeypatch, items)
    assert {row["rule"]: row["repo_scope"] for row in body["lessons"]} == {
        f"Rule {n}.": selector for n, selector in enumerate(selectors.values())
    }


@pytest.mark.asyncio
async def test_a_retier_with_a_selector_skips_a_copy_whose_stored_scope_is_unusable(
    monkeypatch,
) -> None:
    # An imported absolute path folds onto ``src/pkg`` but names no repository.
    copies = [
        MemoryItem(id=f"id-{n}", kind="rule", text=RULE, scopes=(stored,), revision=1)
        for n, stored in enumerate(("repo:src/pkg", "repo:/src/pkg"))
    ]
    provider = _Provider(copies)
    response = await lesson_routes.update(
        SimpleNamespace(push_refresh=lambda *_a: None),
        _route(monkeypatch, provider),
        store=STORE,
        session_key=SESSION,
        rule=RULE,
        repo_scope="src/pkg",
        current="always",
        applies="on_topic",
    )
    assert json.loads(response.text) == {"ok": True, "outcome": "updated"}
    assert provider.written == [copies[0].id]


def _dated(n: int) -> MemoryItem:
    return MemoryItem(
        id=f"id-{n}", kind="rule", text=f"Lesson {n}.", created_at=BASE + n, updated_at=BASE + n
    )


def _rules(body: dict) -> list[str]:
    return [row["rule"] for row in body["lessons"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("provider_order", ["oldest_first", "newest_first"])
async def test_the_first_page_is_the_newest_window_oldest_first(
    monkeypatch, provider_order
) -> None:
    from kiro_crew import mcp_core
    from kiro_crew.mcp_tools import learn

    items = [_dated(n) for n in range(1, COUNT + 1)]
    if provider_order == "newest_first":
        items.reverse()
    older = COUNT - PAGE
    first = await _page(monkeypatch, items)
    assert _rules(first) == [f"Lesson {n}." for n in range(older + 1, COUNT + 1)]
    assert first["total"] == COUNT and first["truncated"] is True
    rest = await _page(monkeypatch, items, offset=PAGE)
    assert _rules(rest) == [f"Lesson {n}." for n in range(1, older + 1)]

    monkeypatch.setattr(mcp_core, "_get", lambda path, *a, **k: first)
    text = learn.learn_list("learn_list", {})
    assert f"Lesson {COUNT}." in text
    assert f"{older} older not shown -- pass offset={PAGE}" in text


@pytest.mark.asyncio
async def test_an_undated_lesson_reads_as_the_oldest(monkeypatch) -> None:
    undated = [MemoryItem(id=f"u{n}", kind="rule", text=f"Undated {n}.") for n in (1, 2)]
    # The epoch itself is a valid stamp, so a lesson stamped there is newer than undated.
    epoch = MemoryItem(id="e", kind="rule", text="Epoch.", created_at=0.0, updated_at=0.0)
    items = [epoch, undated[1], _dated(1), _dated(2), undated[0]]
    dated = ["Epoch.", "Lesson 1.", "Lesson 2."]
    assert _rules(await _page(monkeypatch, items, limit=len(dated))) == dated
    # Same-time lessons are put in id order, whatever order the provider listed them in.
    assert _rules(await _page(monkeypatch, items, offset=len(dated))) == [
        "Undated 1.",
        "Undated 2.",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("provider_order", ["oldest_first", "newest_first"])
async def test_a_lesson_lists_by_when_it_last_changed(monkeypatch, provider_order) -> None:
    # As Crew's own list orders by ``updated_at``: the lesson written first but changed
    # last reads as newer than one written later, and one with no ``updated_at`` reads
    # by its ``created_at``.
    items = [
        MemoryItem(id="a", kind="rule", text="Changed.", created_at=BASE + 1, updated_at=BASE + 3),
        MemoryItem(id="b", kind="rule", text="Kept.", created_at=BASE + 2, updated_at=BASE + 2),
        MemoryItem(id="c", kind="rule", text="Created.", created_at=BASE + 4),
    ]
    if provider_order == "newest_first":
        items.reverse()
    assert _rules(await _page(monkeypatch, items)) == ["Kept.", "Changed.", "Created."]


@pytest.mark.asyncio
@pytest.mark.parametrize("provider_order", ["oldest_first", "newest_first"])
@pytest.mark.parametrize("tied", [None, BASE], ids=["undated", "dated"])
async def test_removing_duplicates_keeps_the_oldest_copy(monkeypatch, provider_order, tied) -> None:
    # Two copies tie for the oldest creation stamp, or have none, which reads as the
    # oldest; the id breaks the tie. The third copy is newer. Their update stamps run the
    # other way: the oldest copy is the one written first, not the one changed first.
    copies = [
        MemoryItem(id=f"c{n}", kind="rule", text=RULE, created_at=stamp, updated_at=BASE + 3 - n)
        for n, stamp in enumerate((tied, tied, BASE + 1))
    ]
    oldest = copies[0].id
    if provider_order == "newest_first":
        copies.reverse()
    provider = _Provider(copies)
    response = await lesson_routes.delete(
        SimpleNamespace(push_refresh=lambda *_a: None),
        _route(monkeypatch, provider),
        store=STORE,
        session_key=SESSION,
        rule=RULE,
        repo_scope=None,
        scoped=False,
        exact=True,
        keep_one=True,
    )
    assert json.loads(response.text)["ok"] is True
    assert sorted(provider.deleted) == sorted(c.id for c in copies if c.id != oldest)

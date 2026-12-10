"""The store's manual refresh: ``POST /api/app-store/refresh``.

Three contracts, asserted separately because they fail differently:

1. ``forget_cache()`` clears BOTH things a document module remembers -- a stale
   document (``CACHE_TTL`` not yet expired) and a ``_fetchFailedAt`` failure
   sentinel (``FAILURE_TTL`` back-off). The sentinel case is the one that
   motivated the feature: while it lasts, a store with no fresh copy answers
   from the seed listing with nothing the user can do about it from the UI.

2. The refresh handler drops all three published-document caches and never
   fetches: the follow-up ``GET /api/apps/registry`` pays the fetch on the
   exact same code path as a cold start, so refresh cannot behave differently
   from the load it is trying to repair.

3. Refresh is a POST, never a side effect of the listing GET. Deleting caches
   and triggering outbound fetches is a state change, and a state-changing GET
   is reachable by cross-site top-level navigation with a valid SameSite=Lax
   cookie -- exactly the request the CSRF middleware never sees. So the plain
   GET must stay read-only.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.apps import official_catalog as oc
from kiro_crew.apps import official_category_order as oco
from kiro_crew.apps import official_editorial as oe
from kiro_crew.apps import official_usage_scores as ous
from kiro_crew.apps import routes

# ---------------------------------------------------------------------------
# forget_cache() on each document module
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "mod", [oc, oco, oe, ous], ids=["catalog", "category-order", "editorial", "usage-scores"]
)
class TestForgetCache:
    def test_drops_a_cached_document(self, mod, monkeypatch, tmp_path):
        path = tmp_path / "doc.json"
        monkeypatch.setattr(mod, "_cache_path", lambda: path)
        path.write_text(json.dumps({"schemaVersion": 1, "apps": []}), encoding="utf-8")
        mod.forget_cache()
        assert not path.exists()

    def test_drops_a_failure_sentinel(self, mod, monkeypatch, tmp_path):
        # The case the feature exists for: the back-off memory must not survive
        # an explicit refresh, or the refresh would answer from the seed for up
        # to FAILURE_TTL and look like it did nothing.
        monkeypatch.setattr(mod, "_cache_path", lambda: tmp_path / "doc.json")
        mod._write_failure()
        assert list(tmp_path.iterdir()), "the failure memory was written"
        mod.forget_cache()
        assert list(tmp_path.iterdir()) == []

    def test_missing_cache_is_a_no_op(self, mod, monkeypatch, tmp_path):
        monkeypatch.setattr(mod, "_cache_path", lambda: tmp_path / "absent.json")
        neighbour = tmp_path / "other.json"
        neighbour.write_text("{}", encoding="utf-8")
        mod.forget_cache()  # must not raise
        assert sorted(p.name for p in tmp_path.iterdir()) == ["other.json"]

    def test_an_unlink_error_never_raises(self, mod, monkeypatch, tmp_path):
        # Same degrade-don't-500 contract as every other disk touch in these
        # modules: a refresh that cannot delete answers like a plain load.
        class _Boom:
            def unlink(self, missing_ok=False):
                raise OSError("locked")

            def with_suffix(self, suffix):
                return self

        monkeypatch.setattr(mod, "_cache_path", lambda: _Boom())
        mod.forget_cache()  # must not raise


# ---------------------------------------------------------------------------
# POST /api/app-store/refresh, and the GET staying read-only
# ---------------------------------------------------------------------------


class _FakeRequest:
    """Minimal stand-in: the listing reads only ``app`` (no ``state``) off the request."""

    app: dict[str, Any] = {}


class _OwnerRequest(dict):
    """The dashboard owner's request: the refresh is owner-only."""

    app: dict[str, Any] = {"state": SimpleNamespace(owner_id="owner")}

    def __init__(self) -> None:
        super().__init__(user="owner", app="")


@pytest.fixture()
def _stubbed_lists(monkeypatch):
    """Keep the GET test about read-only-ness: every list source is stubbed."""

    async def _apps():
        return [{"name": "demo", "tags": ["git"]}]

    async def _no_catalog():
        return []

    monkeypatch.setattr(routes, "list_registry", _apps)
    monkeypatch.setattr(routes, "list_catalog_apps", _no_catalog)
    monkeypatch.setattr(routes, "load_category_order", lambda: [])
    monkeypatch.setattr(routes, "load_sections", lambda: [])
    monkeypatch.setattr(routes, "load_usage_scores", lambda: {})
    monkeypatch.setattr(routes, "get_server_platform", lambda: {"os": "linux", "arch": "x86_64"})


@pytest.fixture()
def _forget_counter(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(routes.official_catalog, "forget_cache", lambda: calls.append("catalog"))
    monkeypatch.setattr(routes, "forget_category_order_cache", lambda: calls.append("order"))
    monkeypatch.setattr(routes, "forget_editorial_cache", lambda: calls.append("editorial"))
    monkeypatch.setattr(routes, "forget_usage_scores_cache", lambda: calls.append("scores"))
    return calls


async def _noop_announce(_request: Any, _rows: Any) -> None:
    return None


def _body(resp: Any) -> dict[str, Any]:
    return json.loads(resp.body.decode("utf-8"))


@pytest.mark.asyncio
class TestRegistryRefreshEndpoint:
    async def test_refresh_drops_every_document_cache(self, _forget_counter):
        resp = await routes.handle_registry_refresh(_OwnerRequest())  # type: ignore[arg-type]
        assert resp.status == 200
        assert _body(resp) == {"ok": True}
        assert sorted(_forget_counter) == ["catalog", "editorial", "order", "scores"]

    async def test_the_listing_says_when_it_is_the_offline_fallback(
        self, _stubbed_lists, monkeypatch
    ):
        # Offline the catalog answers nothing and the seed listing renders with a
        # 200, so the flag is the only way a refresh can tell the user why the
        # store shrank.
        resp = await routes.handle_registry(_FakeRequest())  # type: ignore[arg-type]
        assert _body(resp)["catalogUnavailable"] is True

        async def _catalog():
            return [{"name": "from-catalog"}]

        monkeypatch.setattr(routes, "list_catalog_apps", _catalog)
        monkeypatch.setattr(routes, "_announce_app_updates", _noop_announce)
        resp = await routes.handle_registry(_FakeRequest())  # type: ignore[arg-type]
        assert _body(resp)["catalogUnavailable"] is False

    async def test_the_listing_says_when_the_operator_held_the_catalog_off(
        self, _stubbed_lists, monkeypatch
    ):
        # A store held off the network chose its offline listing, so the page must
        # not read it as a failed update check; an unreachable catalog still does.
        monkeypatch.setattr(oc, "store_fetch_skipped", lambda: False)
        body = _body(await routes.handle_registry(_FakeRequest()))  # type: ignore[arg-type]
        assert (body["catalogUnavailable"], body["catalogFetchSkipped"]) == (True, False)

        monkeypatch.setattr(oc, "store_fetch_skipped", lambda: True)
        body = _body(await routes.handle_registry(_FakeRequest()))  # type: ignore[arg-type]
        assert (body["catalogUnavailable"], body["catalogFetchSkipped"]) == (True, True)

        async def _catalog():
            return [{"name": "from-catalog"}]

        # A fresh saved catalog still renders with the switch on: nothing was skipped.
        monkeypatch.setattr(routes, "list_catalog_apps", _catalog)
        monkeypatch.setattr(routes, "_announce_app_updates", _noop_announce)
        body = _body(await routes.handle_registry(_FakeRequest()))  # type: ignore[arg-type]
        assert (body["catalogUnavailable"], body["catalogFetchSkipped"]) == (False, False)

    async def test_the_listing_get_never_drops_a_cache(self, _stubbed_lists, _forget_counter):
        # The read path must stay read-only: a state-changing GET would be
        # reachable by cross-site navigation, behind the CSRF middleware's back.
        resp = await routes.handle_registry(_FakeRequest())  # type: ignore[arg-type]
        assert resp.status == 200
        assert _forget_counter == []

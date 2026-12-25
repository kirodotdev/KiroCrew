"""Every route the gateway registers has a label, or a line in the shrink-only baseline.

A label is an entry in ``kiro_crew.dashboard.route_access.ROUTES``. The baseline,
``.github/route-access-baseline.txt``, lists the routes that had none when the table
arrived. A route added without a label is in neither, and fails here.

The live router is the one ``test_dashboard_route_table.py`` reads. A route an installed
app registers at run time is not in it, and neither is an app window route, which the
gateway adds for each ``/app-windows/<app>/<name>.html`` file a frontend build holds.

The routes named in the unit tests below are invented.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.dashboard import route_access
from kiro_crew.dashboard.route_access import STABLE, UNSTABLE, RouteAccess

BASELINE = Path(__file__).resolve().parent.parent / ".github" / "route-access-baseline.txt"

Route = tuple[str, str]


def _read_baseline() -> list[Route]:
    """The baseline's rows in file order, as (METHOD, path)."""
    rows: list[Route] = []
    for line in BASELINE.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        method, _, path = line.partition(" ")
        rows.append((method, path))
    return rows


def _order(route: Route) -> tuple[str, str]:
    """The baseline's sort key: by path, then by method."""
    return (route[1], route[0])


def _without_implied_head(routes: set[Route]) -> set[Route]:
    """Drop each HEAD route that sits beside a GET route of the same path.

    Registering a GET route registers that HEAD route too, and it takes the GET
    route's label, so it needs no entry and no row of its own.
    """
    return {r for r in routes if r[0] != "HEAD" or ("GET", r[1]) not in routes}


def _unlabelled(
    routes: set[Route], baseline: set[Route], labels: Mapping[Route, RouteAccess]
) -> list[Route]:
    """The routes with neither a label nor a baseline row."""
    return sorted((r for r in routes if r not in labels and r not in baseline), key=_order)


def _malformed(labels: Mapping[Route, RouteAccess]) -> list[Route]:
    """The entries whose action name or tier is not a valid one."""
    return sorted(
        (
            key
            for key, entry in labels.items()
            if not route_access.ACTION_NAME_RE.fullmatch(entry.action)
            or entry.tier not in route_access.TIERS
        ),
        key=_order,
    )


async def _live_routes(tmp_path: Path, monkeypatch: Any) -> set[Route]:
    """The routes one live router registers: ``_dashboard`` runs a full startup per use."""
    from test_dashboard_server_startup_coverage import _dashboard

    from kiro_crew.dashboard import server

    # Development mode registers a route a default startup does not.
    monkeypatch.delenv("KIROCREW_DEV_MODE", raising=False)
    # A local frontend build adds one route per app window file it holds. Those routes
    # come from the files on disk, not from the code this table labels.
    monkeypatch.setattr(server, "_DIST_DIR", tmp_path / "no-dist")
    async with _dashboard(tmp_path, monkeypatch) as (runner, _state, _spies):
        registered = {
            (route.method, route.resource.canonical)
            for route in runner.app.router.routes()
            if route.resource is not None
        }
    return _without_implied_head(registered)


def _labels() -> dict[Route, RouteAccess]:
    # A built-in labels its own in-gateway routes, so the core table names no app.
    return {**route_access.ROUTES, **route_access.builtin_labels()}


def _missing_message(missing: list[Route]) -> str:
    return (
        "routes with no entry in kiro_crew.dashboard.route_access.ROUTES "
        "(add one; the baseline only shrinks, see "
        "docs/system-specs/modules/route-access.md):\n"
        + "\n".join(f"{method} {path}" for method, path in missing)
    )


#: The runtime fabric's routes: labelled in ROUTES, registered only with the fabric on.
_FABRIC_ONLY_ROUTES = [
    ("POST", "/api/agent-ask/watch"),
    ("POST", "/api/work-ledger/dispatch"),
    ("POST", "/api/work-ledger/grant-mcp"),
]


@pytest.mark.asyncio
async def test_every_registered_route_is_labelled_or_baselined(
    tmp_path: Path, monkeypatch: Any, runtime_fabric_on: None
) -> None:
    live = await _live_routes(tmp_path, monkeypatch)
    labels = _labels()
    missing = _unlabelled(live, set(_read_baseline()), labels)
    assert missing == [], _missing_message(missing)

    # A label whose key matches no route labels nothing: a typo, or a route that moved.
    orphans = sorted(set(labels) - live, key=_order)
    assert orphans == [], "ROUTES entries that name no registered route:\n" + "\n".join(
        f"{method} {path}" for method, path in orphans
    )


@pytest.mark.parametrize(
    ("method", "path", "action", "tier"),
    [
        (
            "POST",
            "/v1/crew/approvals/{approval_id}/decision",
            "crew_api.approvals.embed_decide",
            route_access.PREVIEW,
        ),
        ("GET", "/embed/approval", "crew_api.embed.approval.resolve", route_access.PREVIEW),
        ("GET", "/embed/sign-in", "crew_api.embed.sign_in_page", route_access.PREVIEW),
    ],
)
def test_embed_labels_match_the_contract_and_record_writes(method, path, action, tier) -> None:
    assert route_access.ROUTES[(method, path)] == RouteAccess(action, tier)


@pytest.mark.asyncio
async def test_with_the_fabric_off_the_only_unregistered_labels_are_the_fabrics(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Off, every route is labelled or baselined, and the labels that name no route are
    exactly the fabric's three: none of them is registered."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    live = await _live_routes(tmp_path, monkeypatch)
    labels = _labels()
    missing = _unlabelled(live, set(_read_baseline()), labels)
    assert missing == [], _missing_message(missing)
    assert sorted(set(labels) - live, key=_order) == sorted(_FABRIC_ONLY_ROUTES, key=_order)
    assert not live & set(_FABRIC_ONLY_ROUTES)


def test_a_new_route_without_a_label_or_a_baseline_row_is_reported() -> None:
    new = ("POST", "/api/widgets/{widget_id}/reset")
    labelled = ("GET", "/api/widgets/{widget_id}")
    baselined = ("GET", "/api/widgets")
    labels = {labelled: RouteAccess("widgets.read", UNSTABLE)}

    assert _unlabelled({new, labelled, baselined}, {baselined}, labels) == [new]


def test_a_head_route_beside_its_get_route_needs_no_row() -> None:
    get, head = ("GET", "/api/widgets"), ("HEAD", "/api/widgets")
    lone_head = ("HEAD", "/api/ping")

    assert _without_implied_head({get, head, lone_head}) == {get, lone_head}


def test_baseline_rows_are_well_formed_sorted_and_unique() -> None:
    rows = _read_baseline()
    assert rows, "the baseline is empty: delete the file and this test with it"
    malformed = [r for r in rows if not r[0].isupper() and r[0] != "*" or not r[1].startswith("/")]
    assert malformed == []
    assert rows == sorted(rows, key=_order), "baseline rows are sorted by path, then method"
    assert len(rows) == len(set(rows)), "a baseline row is repeated"


def test_a_labelled_route_has_no_baseline_row() -> None:
    """A route that gains a label leaves the baseline in the same change."""
    labelled = {**route_access.ROUTES, **route_access.builtin_labels()}
    stale = [r for r in _read_baseline() if r in labelled]
    assert stale == [], "delete these baseline rows, the routes are labelled:\n" + "\n".join(
        f"{method} {path}" for method, path in stale
    )


def test_every_label_is_a_well_formed_action_name_and_a_known_tier() -> None:
    assert _malformed(route_access.ROUTES) == []
    assert _malformed(route_access.builtin_labels()) == []


def test_a_builtin_label_is_not_also_in_the_core_table() -> None:
    """One owner per label: a built-in's own route stays out of the core table."""
    assert not set(route_access.builtin_labels()) & set(route_access.ROUTES)


def test_a_malformed_action_name_or_an_unknown_tier_is_reported() -> None:
    good = ("GET", "/api/widgets")
    one_part = ("POST", "/api/widgets")
    upper_case = ("PUT", "/api/widgets")
    bad_tier = ("DELETE", "/api/widgets")
    labels = {
        good: RouteAccess("widgets.read", STABLE),
        one_part: RouteAccess("widgets", UNSTABLE),
        upper_case: RouteAccess("Widgets.Write", UNSTABLE),
        bad_tier: RouteAccess("widgets.delete", "permanent"),
    }

    assert _malformed(labels) == sorted([one_part, upper_case, bad_tier], key=_order)

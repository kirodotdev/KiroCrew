#!/usr/bin/env python3
"""Build the App Store's usage scores from the Kiro Crew app metrics report.

The App Store's "Recommended" order (``website/src/components/appstore/usageRank.ts``)
reads ``usage-scores.json``, published beside ``official-registry.json`` by the
KiroCrewApps catalog and fetched by ``kiro_crew.apps.official_usage_scores``. This
script writes that document's authored form, ``catalog/usage-scores.json`` in a
KiroCrewApps checkout; the catalog's publish step stamps, signs and serves it.
Run it again when a newer report is out; nothing in it is hand-kept.

INPUT. The Kiro Crew metrics report ("Apps" section) embeds its per-app,
per-UTC-day numbers as ``<script type="application/json" id="am-data">``. Those
numbers are daily aggregates from Kiro Crew's usage metrics: how many people had
each app turned on, how many opened it, and the day's uninstall events. Pass
the report's rendered frame HTML or that JSON block saved to a file. The
metrics store is not reachable from public CI, which is why the document is
authored by this script and committed to the catalog, not built by its workflow.

OUTPUT. One aggregate score per app, nothing else: no people counts, no ids.
Only apps the public catalog or the bundled seed lists are kept, so the name or
usage of an app from any other store never lands in this repository.

SCORE. Rates, not sizes, so an old app does not win by age alone::

    open  = (opened + M * p_open) / (turned_on + M)
    leave = (uninstalls + K * p_leave) / (turned_on / days + uninstalls + K)
    score = open * (1 - leave)

``turned_on`` and ``opened`` are person-days summed over the window; ``p_open``
and ``p_leave`` are the same rates over every scored app, and ``M`` / ``K`` pull
an app with little data toward them, so 3 of 3 people opening an app does not
outrank 2,000 of 20,000.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
SEED = REPO / "src" / "kiro_crew" / "apps" / "app-registry.json"

#: The report's own (Chinese) field names for the series this score reads.
TURNED_ON = "开启人数"
OPENED = "打开人数"
UNINSTALLS = "卸载次数"

#: Prior weight in person-days for the open rate, and in people for the leave rate.
OPEN_PRIOR = 1000.0
LEAVE_PRIOR = 30.0

_AM_DATA = re.compile(r'<script[^>]*id="am-data"[^>]*>(.*?)</script>', re.S)


def load_report(path: Path) -> dict[str, Any]:
    """The report's ``am-data`` object, from the saved frame HTML or the bare JSON."""
    text = path.read_text(encoding="utf-8")
    match = _AM_DATA.search(text)
    data = json.loads(match.group(1) if match else text)
    if not isinstance(data, dict) or not isinstance(data.get("apps"), dict) or not data.get("days"):
        raise ValueError(f"{path}: no app metrics (expected the report's am-data block)")
    return data


def public_names(catalog: dict[str, Any] | None) -> set[str]:
    """Names the public catalog or the bundled seed lists: the only names written out."""
    names = {row["name"] for row in json.loads(SEED.read_text(encoding="utf-8")) if row.get("name")}
    if catalog is not None:
        names |= {
            row["name"]
            for row in catalog.get("apps", [])
            if isinstance(row, dict) and row.get("name")
        }
    return names


def count(value: object) -> float:
    """One cell as a number. ``"<3"`` (a suppressed 1 or 2) counts as 1; blank as 0."""
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        if value.startswith("<"):
            return 1.0
        try:
            return float(value.replace(",", ""))
        except ValueError:
            return 0.0
    return 0.0


def build_scores(data: dict[str, Any], names: set[str], days: int) -> dict[str, Any]:
    window = list(data["days"])[-days:]

    def total(series: dict[str, Any], key: str) -> float:
        cells = series.get(key) or {}
        return sum(count(cells.get(day)) for day in window)

    rows = {}
    for name, series in data["apps"].items():
        if name not in names or not isinstance(series, dict):
            continue
        on = total(series, TURNED_ON)
        if on <= 0:
            continue
        rows[name] = (on, min(total(series, OPENED), on), total(series, UNINSTALLS))
    if not rows:
        raise ValueError("no public app has data in the window")

    all_on = sum(on for on, _, _ in rows.values())
    p_open = sum(op for _, op, _ in rows.values()) / all_on
    daily_people = sum(on / len(window) for on, _, _ in rows.values())
    all_left = sum(left for _, _, left in rows.values())
    p_leave = all_left / (daily_people + all_left)

    scores = {}
    for name, (on, op, left) in sorted(rows.items()):
        open_rate = (op + OPEN_PRIOR * p_open) / (on + OPEN_PRIOR)
        leave_rate = (left + LEAVE_PRIOR * p_leave) / (on / len(window) + left + LEAVE_PRIOR)
        scores[name] = round(open_rate * (1 - leave_rate), 4)
    # The catalog's publish step stamps generatedAt and revision; authored input
    # must not carry them.
    return {
        "schemaVersion": 1,
        "source": "Kiro Crew app metrics report, Apps section (daily aggregates)",
        "window": {"from": window[0], "to": window[-1], "days": len(window)},
        "scores": scores,
    }


def fetch_catalog() -> dict[str, Any]:
    """The live public catalog, read through Kiro Crew's own catalog fetch.

    That fetch reads one fixed URL on our origin over https only, refuses
    redirects and caps the body, so no URL this script is given can turn it
    into a file read or a request elsewhere.
    """
    sys.path.insert(0, str(REPO / "src"))
    from kiro_crew.apps.official_catalog import OFFICIAL_CATALOG_URL, fetch_document

    doc = fetch_document(OFFICIAL_CATALOG_URL)
    if doc is None:
        raise SystemExit(f"could not read {OFFICIAL_CATALOG_URL}; pass --catalog <file>")
    return doc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("report", type=Path, help="saved report frame HTML, or its am-data JSON")
    parser.add_argument(
        "--catalog", help="official-registry.json path; default: fetch the live catalog"
    )
    parser.add_argument(
        "--no-catalog", action="store_true", help="keep only names the bundled seed lists"
    )
    parser.add_argument(
        "--days", type=int, default=7, help="UTC days to read, newest last (default 7)"
    )
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        help="where to write it: catalog/usage-scores.json in a KiroCrewApps checkout",
    )
    args = parser.parse_args(argv)

    catalog = None
    if args.catalog:
        catalog = json.loads(Path(args.catalog).read_text(encoding="utf-8"))
    elif not args.no_catalog:
        catalog = fetch_catalog()
    result = build_scores(load_report(args.report), public_names(catalog), max(1, args.days))
    # allow_nan=False: a non-finite score would be invalid JSON for the catalog.
    text = json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False)
    args.out.write_text(text + "\n", encoding="utf-8")
    print(
        f"wrote {len(result['scores'])} scores for {result['window']['from']}..{result['window']['to']} to {args.out}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

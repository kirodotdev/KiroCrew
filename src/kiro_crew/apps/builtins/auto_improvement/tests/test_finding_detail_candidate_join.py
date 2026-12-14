"""A finding's detail shows the evidence of ITS candidate, not a neighbour's.

The ledger keys a finding on a fingerprint and a candidate artifact is named
``c<cycle>_<tier>_<basename>_<symbol>_<digest of the full target>``, so the detail
endpoint joins the two on the target. A target whose slug is a prefix of another's
(``util.py::parse`` and ``util.py::parse_url``), or two files sharing a basename
(``a/util.py::f`` and ``b/util.py::f``), must not pick up each other's artifacts.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew.apps.builtins.auto_improvement.backend import routes, store
from kiro_crew.apps.builtins.auto_improvement.spine.proposer import _disambig as _digest
from kiro_crew.apps.builtins.auto_improvement.spine.proposer import _short
from kiro_crew.apps.builtins.auto_improvement.tests.test_finding_detail import (
    PREFIX,
    _client,
    _write_ledger,
)


@pytest.fixture()
def data_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(store, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(store, "workspace_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(routes, "is_app_enabled", lambda _n: True)
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    store.ensure_layout()
    return tmp_path / "data"


def _write_candidate(root: Path, stem: str, *, signature: str, status: str, diff: str) -> None:
    cand_dir = root / "results" / "candidates"
    cand_dir.mkdir(parents=True, exist_ok=True)
    (cand_dir / f"{stem}.json").write_text(
        json.dumps(
            {
                "status": status,
                "proposal": {"cand_id": stem, "candidate": {"signature": signature}},
            }
        ),
        encoding="utf-8",
    )
    (cand_dir / f"{stem}.diff").write_text(diff, encoding="utf-8")


@pytest.mark.parametrize(
    ("own", "other", "other_kind"),
    [
        ("src/util.py::parse", "src/util.py::parse_url", "bug"),
        # One kind on one basename and symbol is ONE finding (ledger.fingerprint keys on
        # basename + symbol), so two files sharing a name are two findings only across kinds.
        ("a/util.py::f", "b/util.py::f", "perf"),
    ],
    ids=["symbol-prefix", "same-basename-other-kind"],
)
@pytest.mark.asyncio
async def test_detail_does_not_show_a_neighbouring_findings_evidence(
    data_home: Path, own: str, other: str, other_kind: str
) -> None:
    _write_ledger(
        data_home,
        [
            {"fp": "own1", "kind": "bug", "target": own, "status": "failed_gate"},
            {"fp": "oth1", "kind": other_kind, "target": other, "status": "filed"},
        ],
    )
    # The neighbour's artifact sorts first and is the kept one.
    slug_other = routes.progress._target_slug(other)
    slug_own = routes.progress._target_slug(own)
    _write_candidate(
        data_home,
        f"c1_wide_{slug_other}_{_digest(other)}",
        signature="NEIGHBOUR",
        status="kept",
        diff="+NEIGHBOUR\n",
    )
    _write_candidate(
        data_home,
        f"c2_wide_{slug_own}_{_digest(own)}",
        signature="OWN",
        status="rejected",
        diff="+OWN\n",
    )
    client = await _client()
    try:
        own_detail = (await (await client.get(f"{PREFIX}/findings/own1")).json())["finding"]
        other_detail = (await (await client.get(f"{PREFIX}/findings/oth1")).json())["finding"]
    finally:
        await client.close()
    assert own_detail["candidate"]["signature"] == "OWN"
    assert "+OWN" in own_detail["diff"]
    assert other_detail["candidate"]["signature"] == "NEIGHBOUR"


def test_progress_marker_links_the_pull_request_of_its_own_target(data_home: Path) -> None:
    """A candidate's chart marker links the PR filed for its own target, not a prefix's."""
    short = routes.progress._target_slug
    own, other = "src/util.py::parse", "src/util.py::parse_url"
    (data_home / "ledger.jsonl").write_text(
        "\n".join(
            json.dumps(row)
            for row in [
                {"fp": "oth1", "kind": "bug", "target": other, "status": "filed", "cr": "PR-OTHER"},
                {"fp": "own1", "kind": "bug", "target": own, "status": "filed", "cr": "PR-OWN"},
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (data_home / "results").mkdir(parents=True, exist_ok=True)
    cand = f"c1_wide_{short(other)}_{_digest(other)}"
    (data_home / "results" / "candidates.jsonl").write_text(
        json.dumps({"cycle": 1, "cand_id": cand, "status": "kept", "primary_delta": "-1"}) + "\n",
        encoding="utf-8",
    )
    assert routes.progress.read_progress()["points"][0]["pr"] == "PR-OTHER"


async def _own_signature(data_home: Path, history: list[dict], stem: str) -> str:
    """The signature the detail of ``own1`` shows, with one candidate written as ``stem``."""
    _write_ledger(data_home, history)
    _write_candidate(data_home, stem, signature="OWN", status="rejected", diff="+OWN\n")
    client = await _client()
    try:
        detail = (await (await client.get(f"{PREFIX}/findings/own1")).json())["finding"]
    finally:
        await client.close()
    return str((detail.get("candidate") or {}).get("signature") or "")


@pytest.mark.parametrize(
    "target",
    ["src/my-mod.py::Foo", "src/Ünï.py::g", "src/a.py::f__g"],
    ids=["hyphen", "non-ascii", "double-underscore"],
)
@pytest.mark.asyncio
async def test_detail_joins_its_own_candidate_whose_id_spells_the_name_differently(
    data_home: Path, target: str
) -> None:
    """The proposer's ``_short`` keeps what the slug folds; the digest still joins them."""
    row = {"fp": "own1", "kind": "bug", "target": target, "status": "failed_gate"}
    stem = f"c1_wide_{_short(target)}_{_digest(target)}"
    assert await _own_signature(data_home, [row], stem) == "OWN"


@pytest.mark.asyncio
async def test_detail_joins_an_id_from_before_the_digest_whose_symbol_ends_in_hex(
    data_home: Path,
) -> None:
    target = "src/x.py::load_cafef00d"
    row = {"fp": "own1", "kind": "bug", "target": target, "status": "failed_gate"}
    assert await _own_signature(data_home, [row], f"c1_wide_{_short(target)}") == "OWN"
    # A longer basename that ends in this one is another file's candidate.
    neighbour = f"c1_wide_{_short('src/ax.py::load_cafef00d')}"
    assert not routes.progress.cand_matches_target(neighbour, target)


@pytest.mark.asyncio
async def test_detail_joins_the_candidate_of_any_path_its_own_history_names(
    data_home: Path,
) -> None:
    """One kind on one basename and symbol is one finding, so its rows can name two paths."""
    first, latest = "a/util.py::f", "b/util.py::f"
    history = [
        {"fp": "own1", "kind": "bug", "target": first, "status": "failed_gate"},
        {"fp": "own1", "kind": "bug", "target": latest, "status": "seen"},
    ]
    stem = f"c1_wide_{_short(first)}_{_digest(first)}"
    assert await _own_signature(data_home, history, stem) == "OWN"


def test_progress_marker_links_its_pull_request_whose_id_spells_the_name_differently(
    data_home: Path,
) -> None:
    target = "src/my-mod.py::Foo"
    (data_home / "ledger.jsonl").write_text(
        json.dumps({"fp": "own1", "kind": "bug", "target": target, "status": "filed", "cr": "PR"})
        + "\n",
        encoding="utf-8",
    )
    (data_home / "results").mkdir(parents=True, exist_ok=True)
    cand = f"c1_wide_{_short(target)}_{_digest(target)}"
    (data_home / "results" / "candidates.jsonl").write_text(
        json.dumps({"cycle": 1, "cand_id": cand, "status": "kept", "primary_delta": "-1"}) + "\n",
        encoding="utf-8",
    )
    assert routes.progress.read_progress()["points"][0]["pr"] == "PR"

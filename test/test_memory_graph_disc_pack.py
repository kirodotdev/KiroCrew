"""The page's disc packer (``website/src/pages/overview/memoryGraph/discPack.ts``)
is the build's ``_separate``, bit for bit.

``website/src/test/fixtures/discPack.json`` holds disc inputs and the shifts
Python works out for them, the way the page does: ``PACK_ROUNDS`` rounds of
``memory_graph_layout._separate``, then one round at a time while two rims
touch. This test works them out again and compares every number exactly; the
page's own test (``discPack.test.ts``) runs ``discShifts`` on the same inputs
and compares with ``Object.is``. Write the file again with
``python test/test_memory_graph_disc_pack.py`` (inputs kept, shifts redone).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

from kiro_crew import memory_graph_layout as gl

FIXTURE = Path(__file__).resolve().parents[1] / "website/src/test/fixtures/discPack.json"
#: As discPack.ts: PACK_ROUNDS, PACK_MORE_ROUNDS.
ROUNDS, MORE_ROUNDS = 200, 1800


def _touching(cp: np.ndarray, rad: np.ndarray) -> bool:
    d = np.sqrt(((cp[:, None, :] - cp[None, :, :]) ** 2).sum(-1))
    np.fill_diagonal(d, np.inf)
    return bool((d <= rad[:, None] + rad[None, :]).any())


def shifts(xs: list[float], ys: list[float], rs: list[float]) -> tuple[list[float], int]:
    """Each disc's (dx, dy), flat, and the rounds taken past ROUNDS."""
    cp0 = np.stack([np.array(xs, np.float64), np.array(ys, np.float64)], 1)
    rad = np.array(rs, np.float64)
    gap = float(np.median(rad)) * 0.35
    cp = gl._separate(cp0, rad, gap, ROUNDS)
    extra = 0
    while extra < MORE_ROUNDS and _touching(cp, rad):
        cp = gl._separate(cp, rad, gap, 1)
        extra += 1
    assert not _touching(cp, rad), "the page would spread these apart instead"
    return [float(v) for v in (cp - cp0).reshape(-1)], extra


def test_the_page_packer_fixture_is_what_python_works_out() -> None:
    cases = json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"]
    assert {c["name"] for c in cases} == {"one store", "five times the discs"}
    for case in cases:
        got, extra = shifts(case["x"], case["y"], case["r"])
        assert extra == case["extra"], case["name"]
        assert len(got) == 2 * len(case["r"])
        assert got == case["shifts"], case["name"]
    # One case clears its rims in PACK_ROUNDS, one needs rounds past them.
    assert sorted(c["extra"] > 0 for c in cases) == [False, True]


def _write() -> None:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    for case in data["cases"]:
        case["shifts"], case["extra"] = shifts(case["x"], case["y"], case["r"])
    FIXTURE.write_text(json.dumps(data, separators=(",", ":")) + "\n", encoding="utf-8")


if __name__ == "__main__":
    _write()
    sys.exit(0)

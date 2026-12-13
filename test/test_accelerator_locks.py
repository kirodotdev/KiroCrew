"""The hash locks the on-demand accelerators install from (``accelerator_locks``).

Every distribution is pinned with ``==`` and at least one sha256, the pins agree with
the declared ranges, and the locks ship as package data.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from kiro_crew import extras

_REPO = Path(__file__).resolve().parents[1]


def _pins(name: str) -> dict[str, tuple[str, list[str]]]:
    text = (extras.ACCELERATOR_LOCKS_DIR / f"{name}.txt").read_text(encoding="utf-8")
    pins: dict[str, tuple[str, list[str]]] = {}
    for block in re.split(r"\n(?=[a-z])", text):
        head = re.match(r"([a-z][a-z0-9-]*)==(\S+)", block)
        if head:
            pins[head.group(1)] = (head.group(2), re.findall(r"--hash=sha256:([0-9a-f]+)", block))
    return pins


@pytest.mark.parametrize(
    ("name", "dists"),
    [("memory-index", {"usearch", "numkong"}), ("faiss-cpu", {"faiss-cpu"})],
)
def test_every_locked_distribution_is_pinned_and_hashed(name: str, dists: set[str]) -> None:
    pins = _pins(name)
    assert set(pins) == dists
    for dist, (version, hashes) in pins.items():
        assert re.fullmatch(r"\d+(\.\d+)*", version), dist
        assert hashes, dist
        assert all(len(h) == 64 for h in hashes), dist


def test_the_usearch_pin_is_inside_the_memory_index_extra_range() -> None:
    version, _ = _pins("memory-index")["usearch"]
    (spec,) = extras.requirements_for_extra("memory-index")
    low, high = re.fullmatch(r"usearch>=([\d.]+),<(\d+)", spec).groups()  # type: ignore[union-attr]
    as_tuple = tuple(int(p) for p in version.split("."))
    assert tuple(int(p) for p in low.split(".")) <= as_tuple < (int(high),)


def test_the_locks_dependencies_are_core_requirements() -> None:
    # pip runs with --no-deps, so what the locked wheels import must already be there.
    cfg = (_REPO / "setup.cfg").read_text(encoding="utf-8")
    for dist in ("numpy", "tqdm", "packaging"):
        assert re.search(rf"^\s+{dist}[><=]", cfg, re.M), dist


def test_the_locks_ship_as_package_data() -> None:
    cfg = (_REPO / "setup.cfg").read_text(encoding="utf-8")
    assert "    accelerator_locks/*.txt\n" in cfg


def test_the_pip_arguments_refuse_any_unlisted_wheel() -> None:
    args = extras.accelerator_pip_args("faiss-cpu")
    assert {"--no-deps", "--require-hashes", "--only-binary=:all:", "-r"} <= set(args)
    assert args[-1] == str(extras.ACCELERATOR_LOCKS_DIR / "faiss-cpu.txt")

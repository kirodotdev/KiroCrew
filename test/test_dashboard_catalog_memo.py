"""The shipped half of the template registry is read once while its files are unchanged.

``list_templates`` keeps the shipped scan on a stamp of what that scan reads, so an
unchanged shipped folder costs no file reads on a repeat call. Each case seeds its own
shipped root, freezes the catalog's clock at its own binding and sets file times with
``os.utime``, so nothing here leans on the real shipped folder or on a clock tick.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import agent_panel
from kiro_crew.dashboard_templates import catalog

PAGE = '<div><b data-dashboard-field="phase"></b></div>'
#: Far enough back that a stamp of these files is past the racy window.
_AGED_NS = 10 * catalog._RACY_WINDOW_NS
#: Inside the racy window, so a stamp of these files proves nothing.
_YOUNG_NS = catalog._RACY_WINDOW_NS // 2


def _write(directory: Path, template_id: str, *, version: int = 1, source: str = "builtin") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    manifest = {
        "id": template_id,
        "version": version,
        "title": f"{template_id} board",
        "description": "A template these tests own.",
        "source": source,
        "fields": {"phase": {"type": "string", "source": {"agentic": True}}},
    }
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (directory / "template.html").write_text(PAGE, encoding="utf-8")
    return directory


@pytest.fixture
def now(_floor_monkeypatch) -> int:
    frozen = time.time_ns()
    _floor_monkeypatch.setattr(catalog, "time", SimpleNamespace(time_ns=lambda: frozen))
    return frozen


def _set_times(root: Path, at_ns: int) -> None:
    for path in sorted(root.rglob("*")):
        os.utime(path, ns=(at_ns, at_ns))


@pytest.fixture
def shipped(tmp_path, _floor_monkeypatch, now: int) -> Path:
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    root = tmp_path / "builtin"
    _write(root / "alpha-board", "alpha-board")
    _write(root / "beta-board", "beta-board")
    # A broken member: reported as a problem, and the report is kept with the scan.
    _write(root / "gamma-board", "not-gamma")
    _set_times(root, now - _AGED_NS)
    _floor_monkeypatch.setattr(catalog, "builtin_dir", lambda: root)
    return root


@pytest.fixture
def loads(_floor_monkeypatch) -> list[str]:
    seen: list[str] = []
    real = catalog.load_template

    def counted(directory: Path):
        seen.append(directory.name)
        return real(directory)

    _floor_monkeypatch.setattr(catalog, "load_template", counted)
    return seen


def _seeded(root: Path) -> list[str]:
    return sorted(p.name for p in root.iterdir())


def _shape(found: catalog.Catalog) -> tuple[object, ...]:
    return (
        [(e.id, e.version, e.origin, e.html, e.directory) for e in found.entries],
        found.problems,
    )


def _rewrite_keeping_mtime(directory: Path, version: int, *, replace: bool = False) -> None:
    """Write a new manifest into *directory* and put its old mtime back."""
    target = directory / "manifest.json"
    before = target.stat()
    staged = directory / "manifest.json.new" if replace else target
    manifest = json.loads(target.read_text(encoding="utf-8"))
    manifest["version"] = version
    staged.write_text(json.dumps(manifest), encoding="utf-8")
    if replace:
        os.replace(staged, target)
    os.utime(target, ns=(before.st_mtime_ns, before.st_mtime_ns))
    after = target.stat()
    assert after.st_mtime_ns == before.st_mtime_ns
    assert (after.st_ino != before.st_ino) == replace


def test_an_unchanged_shipped_folder_is_read_once(shipped: Path, loads: list[str]) -> None:
    first = catalog.list_templates()
    assert sorted(loads) == _seeded(shipped)
    loads.clear()
    second = catalog.list_templates()
    assert loads == []
    assert _shape(second) == _shape(first)
    assert [e.id for e in second.entries] == ["alpha-board", "beta-board"]
    assert [name for name, _ in second.problems] == ["gamma-board"]
    assert catalog.load_one("beta-board").id == "beta-board"
    with pytest.raises(catalog.UnknownTemplate):
        catalog.load_one("gamma-board")
    assert loads == []


def test_a_shipped_file_with_a_new_mtime_is_read_on_the_next_call(
    shipped: Path, loads: list[str], now: int
) -> None:
    assert catalog.load_one("alpha-board").version == 1
    _write(shipped / "alpha-board", "alpha-board", version=2)
    _set_times(shipped / "alpha-board", now - _AGED_NS // 2)
    loads.clear()
    assert catalog.load_one("alpha-board").version == 2
    assert sorted(loads) == _seeded(shipped)


def test_a_shipped_file_with_a_new_size_is_read_on_the_next_call(
    shipped: Path, loads: list[str]
) -> None:
    assert catalog.load_one("alpha-board").version == 1
    _rewrite_keeping_mtime(shipped / "alpha-board", version=1000)
    assert catalog.load_one("alpha-board").version == 1000


def test_a_shipped_file_replaced_by_a_new_inode_is_read_on_the_next_call(
    shipped: Path, loads: list[str]
) -> None:
    assert catalog.load_one("alpha-board").version == 1
    _rewrite_keeping_mtime(shipped / "alpha-board", version=2, replace=True)
    assert catalog.load_one("alpha-board").version == 2


def test_an_added_or_removed_shipped_template_is_seen(
    shipped: Path, loads: list[str], now: int
) -> None:
    catalog.list_templates()
    _write(shipped / "delta-board", "delta-board")
    _set_times(shipped / "delta-board", now - _AGED_NS)
    assert "delta-board" in catalog.list_templates().by_id
    for name in ("manifest.json", "template.html"):
        (shipped / "delta-board" / name).unlink()
    (shipped / "delta-board").rmdir()
    assert "delta-board" not in catalog.list_templates().by_id


def test_a_scan_that_saw_a_young_file_is_not_kept(
    shipped: Path, loads: list[str], now: int
) -> None:
    _set_times(shipped / "alpha-board", now - _YOUNG_NS)
    assert catalog.load_one("alpha-board").version == 1
    # Same size, same mtime, same inode: only the racy window keeps this from going stale.
    _rewrite_keeping_mtime(shipped / "alpha-board", version=2)
    loads.clear()
    assert catalog.load_one("alpha-board").version == 2
    assert sorted(loads) == _seeded(shipped)


def test_the_same_stamp_aged_past_the_window_is_kept(
    shipped: Path, loads: list[str], now: int
) -> None:
    catalog.list_templates()
    _rewrite_keeping_mtime(shipped / "alpha-board", version=2)
    loads.clear()
    # The stamp cannot see this rewrite: the case the racy window exists to rule out.
    assert catalog.load_one("alpha-board").version == 1
    assert loads == []


def test_the_operator_folder_is_still_read_on_every_call(
    shipped: Path, loads: list[str], now: int
) -> None:
    catalog.list_templates()
    operator = agent_panel.data_home() / agent_panel.TEMPLATES_DIRNAME
    _write(operator / "own-board", "own-board", source="user")
    _set_times(operator, now - _AGED_NS)
    loads.clear()
    found = catalog.list_templates()
    assert found.by_id["own-board"].origin == catalog.USER_SOURCE
    assert loads == ["own-board"]

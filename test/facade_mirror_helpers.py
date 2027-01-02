"""A synthetic mirrored family for ``test_facade_mirror*.py``, two owners and a facade,
and the checks that a patch through a facade reaches its owners.

The family is a package ``facade_mirror_case_<test>`` written to ``tmp_path`` -- a facade
in the shape ``kiro_crew._facade_mirror`` documents over two owner modules, ``low`` and
``high`` -- loaded under names unique to the test and registered in :data:`sys.modules`
through ``monkeypatch``, so teardown removes every module it added. A package rather
than three top-level modules, because the owners of a real facade share its top-level
package and the mirrored-owner probe only accepts such an owner. ``second_facade`` adds a
legacy owner and a second facade with ``forwards`` and ``surface``.
"""

from __future__ import annotations

import dataclasses
import importlib.util
import re
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path
from types import ModuleType
from unittest import mock

import pytest
from facade_mirror_scan import global_reads

from kiro_crew import _facade_mirror

_LOW = """
from __future__ import annotations

import json

LIMIT = 3
REGISTRY: dict[str, int] = {}
CLASH = "low"


def helper() -> str:
    return "real"


def low_reads_helper() -> str:
    return helper()


def low_reads_limit() -> int:
    return LIMIT


def low_dumps() -> str:
    return json.dumps({"low": 1})


def low_opens() -> object:
    return open
"""

_HIGH = """
from __future__ import annotations

import json

from {low} import LIMIT, REGISTRY, helper

CLASH = "high"


def high_reads_helper() -> str:
    return helper()


def high_reads_limit() -> int:
    return LIMIT


def high_dumps() -> str:
    return json.dumps({{"high": 1}})


def high_opens() -> object:
    return open
"""

_FACADE = '''
"""A synthetic facade in the documented shape; it also binds one name for its own code."""

from __future__ import annotations

import importlib as _importlib
import sys as _sys
from typing import TYPE_CHECKING

from kiro_crew import _facade_mirror
from {low} import helper

ONLY_HERE = "facade"


def facade_reads_helper() -> str:
    return helper()


_OWNERS = ("{low}", "{high}")
for _owner in _OWNERS:
    _importlib.import_module(_owner)
_EXPORTS: dict[str, str] = {{}}
_EXPORTS.update(
    _facade_mirror.install(_sys.modules[__name__], _OWNERS, excluded=("CLASH",)).served
)
_sys.modules[__name__].__class__ = _facade_mirror.MirroredModule
__all__ = sorted(n for n in set(globals()) | set(_EXPORTS) if not n.startswith("_"))

if TYPE_CHECKING:
    from {low} import LIMIT, REGISTRY, low_dumps, low_opens, low_reads_helper  # noqa: F401
    from {low} import low_reads_limit  # noqa: F401
    from {high} import high_dumps, high_opens, high_reads_helper  # noqa: F401
    from {high} import high_reads_limit  # noqa: F401
'''


@dataclasses.dataclass
class Family:
    """One loaded synthetic family: the facade, its two owners, and their names."""

    facade: ModuleType
    low: ModuleType
    high: ModuleType
    sources: dict[str, str]
    monkeypatch: pytest.MonkeyPatch

    @property
    def index(self) -> _facade_mirror.MirrorIndex:
        return self.facade.__dict__[_facade_mirror.INDEX_ATTRIBUTE]

    @property
    def package_dir(self) -> Path:
        assert self.facade.__file__ is not None
        return Path(self.facade.__file__).parent

    def readers(self) -> tuple[str, str, str]:
        """What every reader of ``helper`` sees right now."""
        return (
            self.low.low_reads_helper(),
            self.high.high_reads_helper(),
            self.facade.facade_reads_helper(),
        )

    def reload_low(self) -> ModuleType:
        """Purge the low owner and import it again from the same file."""
        self.monkeypatch.delitem(sys.modules, self.low.__name__)
        return _load(self.low.__name__, self.package_dir / "low.py", self.monkeypatch)


def _load(
    name: str, path: Path, monkeypatch: pytest.MonkeyPatch, *, package: bool = False
) -> ModuleType:
    """Import *path* as module *name*, registered in sys.modules until teardown."""
    locations = [str(path.parent)] if package else None
    spec = importlib.util.spec_from_file_location(name, path, submodule_search_locations=locations)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    parent, _, leaf = name.rpartition(".")
    if parent:
        # What the import system does at the end of a load, so dotted patch targets
        # resolve through the package as they do for a real family.
        monkeypatch.setattr(sys.modules[parent], leaf, module, raising=False)
    return module


def build_family(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> Family:
    """A package ``facade_mirror_case_<test>`` holding ``low``, ``high`` and ``facade``.

    A package rather than three top-level modules, because the owners of a real facade
    share its top-level package and the mirrored-owner probe only accepts such an owner.
    """
    package = "facade_mirror_case_" + re.sub(r"\W", "_", request.node.name)
    low, high, facade = f"{package}.low", f"{package}.high", f"{package}.facade"
    package_dir = tmp_path / package
    package_dir.mkdir()
    (package_dir / "__init__.py").write_text('"""Synthetic family."""\n', encoding="utf-8")
    _load(package, package_dir / "__init__.py", monkeypatch, package=True)
    sources = {
        low: _LOW,
        high: _HIGH.format(low=low),
        facade: _FACADE.format(low=low, high=high),
    }
    modules = {}
    for name, text in sources.items():
        path = package_dir / f"{name.rpartition('.')[2]}.py"
        path.write_text(text, encoding="utf-8")
        modules[name] = _load(name, path, monkeypatch)
    return Family(
        facade=modules[facade],
        low=modules[low],
        high=modules[high],
        sources=sources,
        monkeypatch=monkeypatch,
    )


def _owners_binding(family: Family, name: str) -> list[str]:
    return [m.__name__ for m in (family.low, family.high) if name in vars(m)]


def _fake() -> str:
    return "fake"


_LEGACY = """
LEGACY = 1


def legacy_reads() -> int:
    return LEGACY
"""

_SECOND_FACADE = """
import importlib as _importlib
import sys as _sys

from kiro_crew import _facade_mirror

_OWNERS = ("{low}", "{high}")
for _owner in _OWNERS:
    _importlib.import_module(_owner)
_importlib.import_module("{legacy}")
_EXPORTS: dict[str, str] = {{}}
_EXPORTS.update(
    _facade_mirror.install(
        _sys.modules[__name__],
        _OWNERS,
        excluded=("CLASH",),
        forwards={{"LEGACY": "{legacy}", "legacy_reads": "{legacy}"}},
        surface={surface},
    ).served
)
_sys.modules[__name__].__class__ = _facade_mirror.MirroredModule
"""


def second_facade(family: Family, surface: object = None) -> tuple[ModuleType, ModuleType]:
    """A legacy owner and a second facade over the family, with forwards and a surface."""
    package = family.facade.__name__.rpartition(".")[0]
    legacy_path = family.package_dir / "legacy.py"
    legacy_path.write_text(_LEGACY, encoding="utf-8")
    legacy = _load(f"{package}.legacy", legacy_path, family.monkeypatch)
    source = _SECOND_FACADE.format(
        low=family.low.__name__,
        high=family.high.__name__,
        legacy=legacy.__name__,
        surface=repr(surface),
    )
    path = family.package_dir / "second.py"
    path.write_text(source, encoding="utf-8")
    return _load(f"{package}.second", path, family.monkeypatch), legacy


def unrouted_patches(index: _facade_mirror.MirrorIndex, names: Iterable[str]) -> list[str]:
    """Patched names an owner binds that the mirror does not route to the owners.

    An excluded name, or one outside the facade's surface: a patch of it through the
    facade lands on the facade alone, so every owner reading it keeps the original.
    """
    owners = [importlib.import_module(owner) for owner in index.owners]
    problems = []
    for name in sorted(set(names)):
        if name in index.holders or name in index.forwards or _facade_mirror._is_dunder(name):
            continue
        binding = [owner.__name__ for owner in owners if name in vars(owner)]
        if binding:
            why = "excluded" if name in index.excluded else "outside the index"
            problems.append(f"{name}: {why}, so a patch through the facade misses {binding}")
    return problems


def patch_reach_failures(facade: ModuleType, names: Iterable[str]) -> list[str]:
    """Each name patched through *facade* that does not reach every member binding it."""
    index: _facade_mirror.MirrorIndex = vars(facade)[_facade_mirror.INDEX_ATTRIBUTE]
    owners = [importlib.import_module(owner) for owner in index.owners]
    failures: list[str] = []
    for name in sorted(set(names)):
        if name in index.excluded:
            failures.append(f"{name}: excluded, so a patch through the facade cannot reach it")
            continue
        if name.startswith("__") and name.endswith("__"):
            continue
        if name in index.forwards:
            forward_owner = importlib.import_module(index.forwards[name])
            with pytest.MonkeyPatch.context() as mp:
                mp.setattr(facade, name, mock.MagicMock(name=f"reach-{name}"))
                if vars(forward_owner).get(name) is not getattr(facade, name):
                    failures.append(f"{name}: the patch missed {forward_owner.__name__}")
            continue
        before = {module.__name__: name in vars(module) for module in (facade, *owners)}
        nobody = not any(before.values())
        sentinel = mock.MagicMock(name=f"reach-{name}")
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(facade, name, sentinel, raising=False)
            missed = [
                owner.__name__
                for owner in owners
                if (before[owner.__name__] or nobody) and vars(owner).get(name) is not sentinel
            ]
            if getattr(facade, name) is not sentinel:
                missed.append(facade.__name__)
            if missed:
                failures.append(f"{name}: the patch missed {missed}")
        after = {module.__name__: name in vars(module) for module in (facade, *owners)}
        if after != before:
            failures.append(f"{name}: the undo left {after}, not {before}")
    return failures


def unreached_readers(index: _facade_mirror.MirrorIndex, sources: Mapping[str, str]) -> list[str]:
    """Owners whose code reads an indexed name as a global without binding it.

    The structural half of patch reach: a write through the facade reaches exactly the
    holders, so an owner that reads a name it does not hold -- falling through to a
    builtin of the same name -- is the one place such a patch would miss. Read from the
    owners' bytecode, so it covers every name at once, patched by a test or not.
    """
    problems = []
    for owner in index.owners:
        for name in sorted(global_reads(sources[owner], owner)):
            holders = index.holders.get(name)
            if holders is not None and owner not in holders:
                problems.append(f"{owner} reads {name} without binding it")
    return problems
